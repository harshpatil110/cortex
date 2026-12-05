import { useState } from 'react'
import { Document, Page, pdfjs } from 'react-pdf'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

export default function PdfViewer({ url }) {
  const [numPages, setNumPages] = useState(null)
  const [pageNumber, setPageNumber] = useState(1)
  if (!url) return <p>No document preview available.</p>
  return (
    <>
      <Document
        file={url}
        onLoadSuccess={({ numPages }) => setNumPages(numPages)}
        error={<p>Unable to load this document.</p>}
        className='max-w-full shadow-sm'
      >
        <Page
          pageNumber={pageNumber}
          width={320}
          renderTextLayer={false}
          renderAnnotationLayer={false}
        />
      </Document>
      {numPages && (
        <div className='flex items-center gap-4 mt-4 text-sm text-stone-600'>
          <button
            disabled={pageNumber <= 1}
            onClick={() => setPageNumber((p) => p - 1)}
          >
            Previous
          </button>
          <span>
            Page {pageNumber} of {numPages}
          </span>
          <button
            disabled={pageNumber >= numPages}
            onClick={() => setPageNumber((p) => p + 1)}
          >
            Next
          </button>
        </div>
      )}
    </>
  )
}
