"""Exercise real Cortex HTTP/provider/storage boundaries with an isolated fixture.

Run from apps/backend: venv/Scripts/python live_workflow_check.py
Uses a fresh synthetic user through FastAPI's dependency override and a temporary
Chroma index. It never changes the production identity or existing user records.
All fixture database rows, storage objects and vectors are removed in finally.
Reports contain only synthetic identifiers, gate results and exception classes.
"""

import argparse
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import fitz
import httpx
import uvicorn
from dotenv import load_dotenv


class LiveCheckError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise LiveCheckError(message)


class LiveWorkflow:
    def __init__(self, timeout=240, formats=None):
        self.user_id = str(uuid.uuid4())
        self.marker = "cortexverify" + uuid.uuid4().hex
        self.timeout = timeout
        self.formats = formats or ["pdf", "web", "image", "video"]
        self.server = None
        self.thread = None
        self.db = None
        self.embedding = None
        self.gates = {}
        self.evidence = {}
        self.fixture_ids = []
        self.cleanup_errors = []
        self.ownership_confirmed = False
        self.auth_user_created = False
        self.current_stage = "initialization"
        self.report_path = (
            Path(__file__).parent
            / ".pytest_cache"
            / ("live-workflow-" + self.user_id + ".json")
        )
        self.index_directory = Path(tempfile.mkdtemp(prefix="cortex-live-index-"))

    def gate(self, name, passed, detail=None):
        self.gates[name] = {"passed": bool(passed)}
        if detail:
            self.gates[name]["detail"] = detail
        self.save_report()
        print(f"{'PASS' if passed else 'FAIL'} {name}", flush=True)

    def save_report(self):
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(
            json.dumps(
                {
                    "synthetic_user_id": self.user_id,
                    "marker": self.marker,
                    "fixture_ids": self.fixture_ids,
                    "gates": self.gates,
                    "evidence": self.evidence,
                    "cleanup_errors": self.cleanup_errors,
                    "temporary_index": str(self.index_directory),
                    "identity": "FastAPI dependency override; production unchanged",
                    "temporary_auth_user": self.auth_user_created,
                    "requested_formats": self.formats,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def initialize(self):
        load_dotenv(Path(__file__).with_name(".env"))
        os.environ["CHROMA_PERSIST_PATH"] = str(self.index_directory)
        for name in (
            "SUPABASE_URL",
            "SUPABASE_SERVICE_ROLE_KEY",
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
        ):
            require(bool(os.getenv(name)), f"Missing required setting: {name}")
        # Import after selecting the isolated index and loading configuration.
        import main
        from middleware.auth import get_current_user
        from services.embedding_service import embedding_service
        from services.syllabus_service import syllabus_service
        from utils.supabase_client import get_supabase_client

        self.app = main.app
        self.app.dependency_overrides[get_current_user] = lambda: self.user_id
        self.embedding = embedding_service
        self.db = get_supabase_client()
        real_syllabus_completion = syllabus_service.client.chat.completions.create

        async def record_real_syllabus(**kwargs):
            response = await real_syllabus_completion(**kwargs)
            self.evidence["syllabus_provider_json"] = response.choices[
                0
            ].message.content
            self.evidence.setdefault("syllabus_provider_attempts", []).append(
                response.choices[0].message.content
            )
            self.save_report()
            return response

        # This records the unchanged real provider response for synthetic
        # resources; it does not replace inference or influence validation.
        syllabus_service.client.chat.completions.create = record_real_syllabus
        logging.getLogger().setLevel(logging.WARNING)
        for logger in ("httpx", "httpx2", "httpcore", "google_genai"):
            logging.getLogger(logger).setLevel(logging.WARNING)
        self.current_stage = "schema_preflight"
        columns = {
            "user_memories": (
                "id,user_id,storage_path,thumbnail_storage_path,indexed,ai_summary"
            ),
            "job_tracking": "id,user_id,memory_id,status,current_stage,error_message",
            "plates": "id,user_id,centroid_member_ids,item_count",
            "memory_plates": "memory_id,plate_id",
            "entity_relationships": "id,source_asset_id,target_asset_id",
            "generated_learning_paths": "id,user_id,syllabus_structure",
        }
        for table, selected in columns.items():
            self.db.table(table).select(selected).limit(0).execute()
        # Ownership is unique and checked before fixture writes. This makes
        # cleanup by user_id safe even if an HTTP response is lost mid-upload.
        for table in (
            "user_memories",
            "job_tracking",
            "plates",
            "generated_learning_paths",
        ):
            rows = (
                self.db.table(table)
                .select("id")
                .eq("user_id", self.user_id)
                .execute()
                .data
            )
            require(not rows, "Synthetic identity collision; no writes performed")
        self.ownership_confirmed = True
        self.gate("schema_preflight", True)
        bucket_entries = self.db.storage.list_buckets()
        buckets = {bucket.name for bucket in bucket_entries}
        require(
            {"pdfs", "thumbnails", "screenshots", "raw-media"}.issubset(buckets),
            "Missing required private media buckets",
        )
        require(
            not any(
                bucket.public
                for bucket in bucket_entries
                if bucket.name in {"pdfs", "thumbnails", "screenshots", "raw-media"}
            ),
            "A required media bucket is publicly readable",
        )
        self.gate("storage_preflight", True)
        try:
            self.db.rpc(
                "lexical_search_memories",
                {
                    "query_text": self.marker,
                    "p_user_id": self.user_id,
                    "p_limit": 20,
                    "p_offset": 0,
                },
            ).execute()
            self.gate("lexical_rpc_preflight", True)
        except Exception as exc:
            self.gate(
                "lexical_rpc_preflight",
                False,
                {
                    "exception": type(exc).__name__,
                    "code": str(getattr(exc, "code", "")),
                    "required_migration": "009_fix_lexical_query_type.sql",
                },
            )
        # Existing deployments can still retain the FK removed by migration008.
        # Probe a checked-empty UUID, then use a real temporary Auth identity so
        # the remaining live paths can be verified without altering constraints.
        self.current_stage = "plain_uuid_preflight"
        probe_id = str(uuid.uuid4())
        try:
            self.db.table("user_memories").insert(
                {
                    "id": probe_id,
                    "user_id": self.user_id,
                    "content_type": "pdf",
                }
            ).execute()
            self.gate("plain_uuid_preflight", True)
        except Exception as exc:
            self.gate(
                "plain_uuid_preflight",
                False,
                {
                    "exception": type(exc).__name__,
                    "code": str(getattr(exc, "code", "")),
                    "required_migration": "008_drop_user_id_fk.sql",
                },
            )
        finally:
            self.db.table("user_memories").delete().eq("id", probe_id).eq(
                "user_id", self.user_id
            ).execute()
        self.current_stage = "temporary_auth_identity"
        created = self.db.auth.admin.create_user(
            {
                "email": self.marker + "@cortex.invalid",
                "password": secrets.token_urlsafe(40),
                "email_confirm": True,
                "user_metadata": {"cortex_live_fixture": self.marker},
            }
        )
        require(created.user is not None, "Temporary Auth identity was not created")
        self.user_id = created.user.id
        self.auth_user_created = True
        self.ownership_confirmed = False
        self.save_report()
        for table in (
            "user_memories",
            "job_tracking",
            "plates",
            "generated_learning_paths",
        ):
            rows = (
                self.db.table(table)
                .select("id")
                .eq("user_id", self.user_id)
                .execute()
                .data
            )
            require(not rows, "New Auth identity unexpectedly has preexisting records")
        self.ownership_confirmed = True
        self.gate("temporary_auth_identity", True)

    def start_server(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=self.port,
                log_level="warning",
                access_log=False,
                lifespan="on",
            )
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            require(self.thread.is_alive(), "Temporary Uvicorn exited during startup")
            require(time.monotonic() < deadline, "Temporary Uvicorn startup timeout")
            time.sleep(0.1)
        return httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}", timeout=90, trust_env=False
        )

    def request(self, client, method, path, expected=200, **kwargs):
        response = client.request(method, path, **kwargs)
        require(
            response.status_code == expected,
            f"{path} returned HTTP {response.status_code}",
        )
        return response

    def wait_for_job(self, client, job_id):
        deadline = time.monotonic() + self.timeout
        previous_stage = None
        while time.monotonic() < deadline:
            response = client.get(f"/api/jobs/{job_id}")
            if response.status_code == 503:
                counter = self.evidence.setdefault("transient_job_poll_503", 0)
                self.evidence["transient_job_poll_503"] = counter + 1
                self.save_report()
                time.sleep(1)
                continue
            require(response.status_code == 200, "Job poll returned unexpected status")
            job = response.json()
            if job.get("current_stage") != previous_stage:
                previous_stage = job.get("current_stage")
                print(f"Job stage: {previous_stage}", flush=True)
            require(job["status"] != "FAILED", "Synthetic PDF ingestion failed")
            if job["status"] == "COMPLETE":
                return
            time.sleep(1)
        raise LiveCheckError("Synthetic PDF ingestion timed out")

    def check_action(self, name, action):
        self.current_stage = name
        try:
            result = action()
            self.gate(name, True)
            return result
        except Exception as exc:
            detail = str(exc) if isinstance(exc, LiveCheckError) else type(exc).__name__
            self.gate(name, False, detail)
            return None

    def finish_ingestion(self, client, accepted, kind):
        memory_id, job_id = accepted["memory_id"], accepted["job_id"]
        self.fixture_ids.append(
            {"memory_id": memory_id, "job_id": job_id, "kind": kind}
        )
        self.save_report()
        self.wait_for_job(client, job_id)
        memory = self.request(client, "GET", f"/api/memories/{memory_id}").json()
        require(memory.get("indexed"), f"{kind} has no vector index")
        require(memory.get("ai_summary", {}).get("title"), f"{kind} has no AI title")
        return memory

    def recall(self, client, memory_id, query):
        response = self.request(
            client,
            "GET",
            "/api/search",
            params={
                "q": query,
                "mode": "semantic",
            },
        )
        require(
            memory_id in {row["id"] for row in response.json()["results"]},
            "Semantic search omitted fixture",
        )

    def verify_web(self, client):
        accepted = self.request(
            client,
            "POST",
            "/api/ingest/url",
            expected=202,
            json={"url": "https://example.com", "content_type": "web_page"},
        ).json()
        memory = self.finish_ingestion(client, accepted, "web")
        text = memory.get("raw_transcript", "").lower()
        require(
            "documentation" in text and "examples" in text,
            "Web scraper lost the example.com documentation facts",
        )
        self.recall(
            client, memory["id"], "Example Domain documentation illustrative examples"
        )

    def generate_media(self):
        from PIL import Image, ImageDraw, ImageFont

        from live_media_check import FIXTURE_LINES, NARRATION

        folder = self.index_directory / "fixtures"
        folder.mkdir(exist_ok=True)
        image_path, narration_path, video_path = (
            folder / "atlas.png",
            folder / "atlas.wav",
            folder / "atlas.mp4",
        )
        font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 42)
        with Image.new("RGB", (1280, 720), "white") as image:
            draw = ImageDraw.Draw(image)
            for index, line in enumerate(FIXTURE_LINES):
                draw.text((65, 80 + index * 100), line, fill="black", font=font)
            image.save(image_path)
        speech = (
            "Add-Type -AssemblyName System.Speech; "
            "$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "try { $speaker.Rate = -1; "
            "$speaker.SetOutputToWaveFile($env:WAVPATH); "
            "$speaker.Speak($env:SPEECH_TEXT) } finally { $speaker.Dispose() }"
        )
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", speech],
            env={
                **os.environ,
                "WAVPATH": str(narration_path),
                "SPEECH_TEXT": NARRATION,
            },
            check=True,
            capture_output=True,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-loop",
                "1",
                "-i",
                str(image_path),
                "-i",
                str(narration_path),
                "-c:v",
                "libx264",
                "-tune",
                "stillimage",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "10",
                "-c:a",
                "aac",
                "-shortest",
                str(video_path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return image_path, video_path

    def verify_media(self, client, path, kind):
        mime = "image/png" if kind == "image" else "video/mp4"
        with path.open("rb") as source:
            accepted = self.request(
                client,
                "POST",
                "/api/ingest/file",
                expected=202,
                files={"file": (self.marker + path.suffix, source, mime)},
            ).json()
        memory = self.finish_ingestion(client, accepted, kind)
        extracted = (memory.get("raw_transcript") or "") + (
            memory.get("ocr_extracted_text") or ""
        )
        require(
            "atlas" in extracted.lower() and "python" in extracted.lower(),
            f"{kind} extraction lost fixture facts",
        )
        if kind == "video":
            require(
                "atlas" in memory.get("raw_transcript", "").lower(),
                "Video audio transcription is absent",
            )
            require(
                "8123" in memory.get("ocr_extracted_text", ""),
                "Video visual OCR is absent",
            )
        self.recall(
            client,
            memory["id"],
            "Project Atlas Python launch April fastapi server port",
        )

    def exercise(self):
        with self.start_server() as client:
            self.current_stage = "health"
            health = self.request(client, "GET", "/api/health").json()
            require(
                all(value == "ok" for value in health.values()),
                "Health dependency unavailable",
            )
            self.gate("health", True)
            self.current_stage = "pdf_ingestion"
            with fitz.open() as document:
                page = document.new_page()
                page.insert_text((50, 70), self.marker, fontsize=10)
                page.insert_text((50, 100), "Quasar cache verification fixture.")
                page.insert_text(
                    (50, 125),
                    "The Quasar cache uses a batch size of 37 and stores 19 shards.",
                )
                page.insert_text(
                    (50, 150),
                    "Cosine similarity retrieves synthetic cache configuration notes.",
                )
                fixture = document.tobytes()
            accepted = self.request(
                client,
                "POST",
                "/api/ingest/file",
                expected=202,
                files={"file": (self.marker + ".pdf", fixture, "application/pdf")},
            ).json()
            memory_id, job_id = accepted["memory_id"], accepted["job_id"]
            self.fixture_ids.append(
                {"memory_id": memory_id, "job_id": job_id, "kind": "pdf"}
            )
            self.save_report()
            self.wait_for_job(client, job_id)
            memory = self.request(client, "GET", f"/api/memories/{memory_id}").json()
            require(memory.get("indexed"), "Completed fixture lacks a vector index")
            require(
                self.marker in memory.get("raw_transcript", ""),
                "PDF text extraction lost marker",
            )
            require(
                memory.get("ai_summary", {}).get("title"),
                "Fixture synthesis produced no title",
            )
            self.gate("pdf_signed_media", bool(memory.get("media_url")))
            self.gate("pdf_ingestion", True)
            if "web" in self.formats:
                self.check_action("web_ingestion", lambda: self.verify_web(client))
            media = None
            if {"image", "video"}.intersection(self.formats):
                media = self.check_action("generate_media", self.generate_media)
            if media:
                os.environ["WHISPER_PROVIDER"] = "groq"
                self.evidence["transcription_provider"] = "groq; isolated test override"
                if "image" in self.formats:
                    self.check_action(
                        "image_ingestion",
                        lambda: self.verify_media(client, media[0], "image"),
                    )
                if "video" in self.formats:
                    self.check_action(
                        "video_ingestion",
                        lambda: self.verify_media(client, media[1], "video"),
                    )
            for mode in ("lexical", "semantic", "hybrid"):
                self.current_stage = mode + "_recall"
                query = (
                    self.marker
                    if mode == "lexical"
                    else "Quasar cache batch size shards"
                )
                response = client.get("/api/search", params={"q": query, "mode": mode})
                ids = {row["id"] for row in response.json().get("results", [])}
                self.gate(
                    mode + "_recall",
                    response.status_code == 200 and memory_id in ids,
                    {"http_status": response.status_code},
                )
            self.check_action(
                "rag_grounding", lambda: self.verify_rag(client, memory_id)
            )
            self.check_action(
                "graph_and_plates", lambda: self.verify_graph(client, memory_id)
            )
            self.check_action(
                "syllabus_persistence", lambda: self.verify_syllabus(client, memory_id)
            )

    def verify_rag(self, client, memory_id):
        response = self.request(
            client,
            "POST",
            "/api/chat",
            json={
                "messages": [],
                "user_message": (
                    "According to the saved Quasar cache notes, "
                    "what are its batch size and shard count?"
                ),
            },
        )
        events = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        require(
            not any(event.get("type") == "error" for event in events),
            "RAG emitted a provider error",
        )
        answer = "".join(
            event.get("text", "") for event in events if event.get("type") == "token"
        )
        sources = [
            source
            for event in events
            if event.get("type") == "sources"
            for source in event["sources"]
        ]
        self.evidence["rag_grounding"] = {
            "synthetic_answer": answer,
            "resolved_source_ids": [source["memory_id"] for source in sources],
        }
        self.save_report()
        require("37" in answer and "19" in answer, "RAG answer omitted fixture facts")
        require(
            any(source["memory_id"] == memory_id for source in sources),
            "RAG fixture citation unresolved",
        )
        require(
            re.search(
                r"(?:\[|【)(?:Memory\s+)?" + re.escape(memory_id) + r"(?:\]|】)",
                answer,
            ),
            "RAG answer omitted an explicit fixture citation",
        )

    def verify_graph(self, client, memory_id):
        graph = self.request(client, "GET", "/api/graph").json()
        expected_ids = {fixture["memory_id"] for fixture in self.fixture_ids}
        require(
            expected_ids.issubset({node["id"] for node in graph["nodes"]}),
            "A fixture is absent from knowledge graph",
        )
        plates = self.request(client, "GET", "/api/plates").json()["data"]
        require(plates, "Fixture was not clustered into a plate")
        require(
            expected_ids.issubset(
                {
                    member_id
                    for plate in plates
                    for member_id in self.request(
                        client, "GET", f"/api/plates/{plate['id']}"
                    ).json()["memory_ids"]
                }
            ),
            "Fixture plate link missing",
        )

    def verify_syllabus(self, client, memory_id):
        syllabus = self.request(
            client,
            "POST",
            "/api/syllabus",
            json={
                "memory_ids": [memory_id],
                "topic_title": "Quasar cache " + self.marker[:20],
            },
        ).json()["data"]
        self.fixture_ids[-1]["syllabus_id"] = syllabus["id"]
        self.save_report()
        detail = self.request(client, "GET", f"/api/syllabus/{syllabus['id']}").json()[
            "data"
        ]
        require(detail == syllabus, "Saved syllabus changed across HTTP reload")
        require(
            detail["syllabus_structure"]["steps"][0]["memory_id"] == memory_id,
            "Syllabus references a different resource",
        )
        persisted = (
            self.db.table("generated_learning_paths")
            .select("id")
            .eq("id", syllabus["id"])
            .eq("user_id", self.user_id)
            .execute()
            .data
        )
        require(persisted, "Syllabus not persisted in real database")
        listed = self.request(client, "GET", "/api/syllabus").json()["data"]
        require(
            syllabus["id"] in {row["id"] for row in listed},
            "Syllabus list missing saved path",
        )

    def stop_server(self):
        if self.server:
            self.server.should_exit = True
        if self.thread:
            self.thread.join(timeout=self.timeout + 15)
            require(
                not self.thread.is_alive(),
                "Temporary server did not stop; do not clean active jobs",
            )

    def cleanup(self):
        self.stop_server()
        if not self.db or not self.ownership_confirmed:
            return
        # Each query is constrained to the fresh identity checked empty before
        # writes. Discovering rows also covers lost HTTP upload responses.
        memories = (
            self.db.table("user_memories")
            .select("id,storage_path,thumbnail_storage_path")
            .eq("user_id", self.user_id)
            .execute()
            .data
            or []
        )
        memory_ids = [row["id"] for row in memories]
        if memory_ids:
            self.db.table("memory_plates").delete().in_(
                "memory_id", memory_ids
            ).execute()
            for column in ("source_asset_id", "target_asset_id"):
                self.db.table("entity_relationships").delete().in_(
                    column, memory_ids
                ).execute()
            if self.embedding:
                self.embedding.collection.delete(ids=memory_ids)
        for bucket in ("pdfs", "thumbnails", "screenshots", "raw-media"):
            objects = self.db.storage.from_(bucket).list(self.user_id)
            keys = [f"{self.user_id}/{obj['name']}" for obj in objects if obj.get("id")]
            if keys:
                self.db.storage.from_(bucket).remove(keys)
            require(
                not [
                    obj
                    for obj in self.db.storage.from_(bucket).list(self.user_id)
                    if obj.get("id")
                ],
                "Fixture storage object remains",
            )
        for table in (
            "generated_learning_paths",
            "job_tracking",
            "user_memories",
            "plates",
        ):
            self.db.table(table).delete().eq("user_id", self.user_id).execute()
            remaining = (
                self.db.table(table)
                .select("id")
                .eq("user_id", self.user_id)
                .execute()
                .data
            )
            require(not remaining, "Synthetic cleanup left rows in " + table)
        if self.auth_user_created:
            self.db.auth.admin.delete_user(self.user_id)
            try:
                remaining_user = self.db.auth.admin.get_user_by_id(self.user_id)
                require(remaining_user.user is None, "Temporary Auth user remains")
            except LiveCheckError:
                raise
            except Exception as exc:
                require(
                    getattr(exc, "status", None) == 404,
                    "Could not verify temporary Auth user deletion",
                )
            self.auth_user_created = False
        self.gate("fixture_cleanup", True)

    def cleanup_index(self):
        # Closing the index system releases SQLite/HNSW before local cleanup.
        if self.embedding:
            self.embedding.chroma_client._system.stop()
            self.embedding.chroma_client.clear_system_cache()
            del self.embedding.collection
            del self.embedding.chroma_client
            import gc

            gc.collect()
        import shutil

        shutil.rmtree(self.index_directory)

    def run(self):
        try:
            self.initialize()
            self.exercise()
        except Exception as exc:
            detail = str(exc) if isinstance(exc, LiveCheckError) else type(exc).__name__
            self.gate(self.current_stage, False, detail)
        finally:
            try:
                self.cleanup()
            except Exception as exc:
                self.cleanup_errors.append(type(exc).__name__)
                self.gate("fixture_cleanup", False, type(exc).__name__)
            try:
                require(
                    not self.thread or not self.thread.is_alive(),
                    "Active fixture job prevents index cleanup",
                )
                self.cleanup_index()
                self.gate("temporary_index_cleanup", True)
            except Exception as exc:
                self.cleanup_errors.append(type(exc).__name__)
                self.gate("temporary_index_cleanup", False, type(exc).__name__)
            self.save_report()
            print("Report:", self.report_path, flush=True)
        return (
            0
            if self.gates and all(gate["passed"] for gate in self.gates.values())
            else 1
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument(
        "--formats",
        nargs="+",
        choices=["pdf", "web", "image", "video"],
        default=["pdf", "web", "image", "video"],
    )
    args = parser.parse_args()
    require("pdf" in args.formats, "The grounded workflow requires its PDF fixture")
    raise SystemExit(LiveWorkflow(timeout=args.timeout, formats=args.formats).run())
