import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'

// The optional module path supports running with an isolated tool installation.
const { PGlite } = await import(process.argv[2] || '@electric-sql/pglite')
const db = new PGlite()
try {
  await db.exec(`
    CREATE SCHEMA auth;
    CREATE TABLE auth.users (id UUID PRIMARY KEY);
    CREATE FUNCTION auth.uid() RETURNS UUID LANGUAGE SQL AS
      'SELECT NULL::UUID';
  `)
  const directory = new URL('../supabase/migrations/', import.meta.url)
  for (const filename of (await readdir(directory)).filter(name => name.endsWith('.sql')).sort()) {
    await db.exec(await readFile(new URL(filename, directory), 'utf8'))
  }
  const user = '00000000-0000-0000-0000-000000000000'
  const foreignUser = '11111111-1111-1111-1111-111111111111'
  const first = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
  const second = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
  const plate = 'cccccccc-cccc-cccc-cccc-cccccccccccc'
  await db.query(`INSERT INTO user_memories (id,user_id,content_type,raw_transcript,ocr_extracted_text)
    VALUES ($1,$2,'pdf','PostgreSQL indexes improve queries',''),
           ($3,$2,'image','','PostgreSQL database diagram'),
           (gen_random_uuid(),$4,'pdf','PostgreSQL private resource','')`,
    [first, user, second, foreignUser])
  await db.query(`INSERT INTO plates (id,user_id,name) VALUES ($1,$2,'Databases')`, [plate, user])
  await db.query(`INSERT INTO memory_plates VALUES ($1,$2)`, [first, plate])
  const search = (...args) => db.query('SELECT * FROM lexical_search_memories($1,$2,$3,$4,$5,$6,$7,$8)', args)
  const all = await search('PostgreSQL', user, 20, 0, null, null, null, null)
  assert.equal(all.rows.length, 2, 'lexical recall + owner isolation')
  assert.equal(Number(all.rows[0].total_count), 2)
  assert.ok(all.rows.every(row => row.snippet.includes('<mark>PostgreSQL</mark>')))
  const filtered = await search('PostgreSQL', user, 20, 0, 'pdf', plate, null, null)
  assert.deepEqual(filtered.rows.map(row => row.id), [first], 'combined type/plate filter')
  const paged = await search('PostgreSQL', user, 1, 1, null, null, null, null)
  assert.equal(paged.rows.length, 1)
  assert.equal(Number(paged.rows[0].total_count), 2)
  const dated = await search('PostgreSQL', user, 20, 0, null, null, '2100-01-01', null)
  assert.equal(dated.rows.length, 0)
  const none = await search('nonexistentword', user, 20, 0, null, null, null, null)
  assert.equal(none.rows.length, 0)
  await db.query('DELETE FROM user_memories WHERE id=$1', [first])
  assert.equal((await db.query('SELECT * FROM memory_plates')).rows.length, 0, 'cascade integrity')
  console.log('PostgreSQL migrations 001–009 and lexical recall/filter/pagination/ownership/cascade checks passed.')
} finally {
  await db.close()
}
