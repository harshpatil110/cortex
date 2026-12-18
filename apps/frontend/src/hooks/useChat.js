import { useEffect, useRef, useState } from 'react'

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

export function useChat() {
  const [messages, setMessages] = useState([])
  const [isStreaming, setIsStreaming] = useState(false)
  const controllerRef = useRef(null)
  useEffect(() => () => controllerRef.current?.abort(), [])

  const sendMessage = async (content) => {
    if (!content.trim() || controllerRef.current) return
    const controller = new AbortController()
    controllerRef.current = controller
    const assistantId = crypto.randomUUID()
    const history = messages.map(({ role, content }) => ({ role, content }))
    setMessages((prev) => [
      ...prev,
      { id: crypto.randomUUID(), role: 'user', content },
      { id: assistantId, role: 'assistant', content: '', sources: [] },
    ])
    setIsStreaming(true)
    const update = (transform) =>
      setMessages((prev) =>
        prev.map((message) =>
          message.id === assistantId ? transform(message) : message
        )
      )
    let reader
    try {
      const response = await fetch(`${API_BASE}/api/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: history, user_message: content }),
        signal: controller.signal,
      })
      if (!response.ok)
        throw new Error('Unable to get a response. Please try again.')
      if (!response.body)
        throw new Error('Streaming is unavailable in this browser.')
      reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let finished = false
      const handleLine = (line) => {
        if (!line.startsWith('data:')) return
        const payload = line.slice(5).trim()
        if (payload === '[DONE]') {
          finished = true
          return
        }
        if (!payload) return
        const data = JSON.parse(payload)
        if (data.type === 'token' && typeof data.text === 'string') {
          update((m) => ({ ...m, content: m.content + data.text }))
        } else if (data.type === 'sources' && Array.isArray(data.sources)) {
          update((m) => ({ ...m, sources: data.sources }))
        } else if (data.type === 'error' || data.error) {
          throw new Error(data.error || 'Unable to complete the answer.')
        }
      }
      while (!finished) {
        const { value, done } = await reader.read()
        buffer += decoder.decode(value, { stream: !done })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        for (const line of lines) {
          handleLine(line)
          if (finished) break
        }
        if (done) {
          if (buffer && !finished) handleLine(buffer)
          break
        }
      }
    } catch (error) {
      if (error.name !== 'AbortError') {
        update((m) => ({
          ...m,
          content: m.content + `\n\nError: ${error.message}`,
        }))
      }
    } finally {
      await reader?.cancel().catch(() => {})
      if (controllerRef.current === controller) {
        controllerRef.current = null
        setIsStreaming(false)
      }
    }
  }

  const clearChat = () => {
    controllerRef.current?.abort()
    controllerRef.current = null
    setIsStreaming(false)
    setMessages([])
  }
  return { messages, isStreaming, sendMessage, clearChat }
}
