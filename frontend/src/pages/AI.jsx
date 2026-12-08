import React, { useState, useRef, useEffect, useCallback, useContext } from 'react';
import { Send, Bot, User, RotateCcw, Copy, Check, Sparkles, Wind, Layers } from 'lucide-react';
import { sendAIMessage, getAISuggestions } from '../services/api';
import { AppContext } from '../context/AppContext';
import { formatTime } from '../utils/formatters';
import { MessageQueue } from '../utils/MessageQueue';

function TypingIndicator() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '12px 16px' }}>
      <div style={{ width: 28, height: 28, borderRadius: '50%', background: 'linear-gradient(135deg,#0ea5e9,#22c55e)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
        <Bot size={14} color="white" />
      </div>
      <div style={{ display: 'flex', gap: 4, alignItems: 'center', padding: '8px 12px',
        background: 'var(--bg-surface-2)', borderRadius: '0 12px 12px 12px' }}>
        {[0,1,2].map(i => (
          <div key={i} style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--primary)',
            animation: `bounce 1.2s ${i * 0.2}s infinite` }} />
        ))}
        <style>{`@keyframes bounce { 0%,80%,100%{transform:scale(0.8);opacity:.5} 40%{transform:scale(1.2);opacity:1} }`}</style>
      </div>
    </div>
  );
}

function Message({ msg }) {
  const isUser  = msg.role === 'user';
  const isError = Boolean(msg.isError);
  const [copied, setCopied] = useState(false);

  // Sanitize content: strip any lingering *** or ** or ### markdown
  const formattedContent = (msg.content || '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*{2,3}([^*]+)\*{2,3}/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/^\s*\*\s+/gm, '- ');

  const handleCopy = () => {
    navigator.clipboard.writeText(formattedContent).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); });
  };

  return (
    <div style={{ display: 'flex', gap: 10, padding: '8px 16px', flexDirection: isUser ? 'row-reverse' : 'row' }}>
      <div style={{ width: 32, height: 32, borderRadius: '50%',
        background: isUser ? 'linear-gradient(135deg,#6366f1,#8b5cf6)' : isError ? 'var(--danger)' : 'linear-gradient(135deg,#0ea5e9,#22c55e)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }} aria-hidden="true">
        {isUser ? <User size={15} color="white" /> : <Bot size={15} color="white" />}
      </div>
      <div style={{ maxWidth: '75%', display: 'flex', flexDirection: 'column', gap: 4, alignItems: isUser ? 'flex-end' : 'flex-start' }}>
        <div style={{ padding: '10px 14px',
          borderRadius: isUser ? '12px 0 12px 12px' : '0 12px 12px 12px',
          background: isUser ? 'var(--primary)' : isError ? 'var(--danger-light)' : 'var(--bg-surface-2)',
          color: isUser ? 'white' : isError ? 'var(--danger-dark)' : 'var(--text-primary)',
          border: isError ? '1px solid var(--danger)' : 'none',
          fontSize: 'var(--text-sm)', lineHeight: 1.65, boxShadow: 'var(--shadow-xs)',
          whiteSpace: 'pre-wrap' }}>
          {formattedContent}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 10, color: 'var(--text-muted)' }}>{formatTime(msg.timestamp)}</span>
          {!isUser && !isError && (
            <button className="btn btn-ghost"
              style={{ padding: '2px 6px', fontSize: 10, color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: 3 }}
              onClick={handleCopy} aria-label="Copy message">
              {copied ? <Check size={10} color="var(--success)" /> : <Copy size={10} />}
              {copied ? 'Copied' : 'Copy'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default function AIPage() {
  const { locationLabel } = useContext(AppContext);
  // derive city name from locationLabel (e.g. "Pune, Maharashtra" -> "Pune")
  const city = (locationLabel ?? 'Pune').split(',')[0].trim();

  const [messages, setMessages] = useState([]);
  const [input, setInput]       = useState('');
  const [isTyping, setIsTyping] = useState(false);
  const [error, setError]       = useState(null);
  const [queueCount, setQueueCount] = useState(0);

  // Dedicated FIFO Queue instance for chat messaging (O(1) enqueue/dequeue)
  const queueRef = useRef(new MessageQueue());
  const isProcessingRef = useRef(false);
  const pendingContentRef = useRef(new Set());
  const sessionVersionRef = useRef(0);
  const cityRef = useRef(city);
  cityRef.current = city;

  const suggestions = getAISuggestions();
  const bottomRef   = useRef(null);
  const inputRef    = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isTyping, queueCount]);

  /**
   * Queue Consumer: Processes messages strictly FIFO.
   */
  const processQueue = useCallback(async () => {
    if (isProcessingRef.current || queueRef.current.isEmpty()) return;

    isProcessingRef.current = true;
    setIsTyping(true);
    setError(null);

    // Dequeue next message in FIFO order
    const nextItem = queueRef.current.dequeue();
    setQueueCount(queueRef.current.size);
    const activeSession = sessionVersionRef.current;

    try {
      const aiMsg = await sendAIMessage(nextItem.content, cityRef.current, nextItem.requestId);
      if (sessionVersionRef.current !== activeSession) return;
      setMessages(prev => prev.some(msg => msg.id === aiMsg.id) ? prev : [...prev, aiMsg]);
    } catch (err) {
      const errMsg = err?.message || 'Failed to get response from Gemini. Please retry.';
      console.error('[AI Chat] Request failed:', {
        requestId: nextItem.requestId,
        question: nextItem.content,
        error: errMsg,
      });
      if (sessionVersionRef.current !== activeSession) return;
      setError(errMsg);
      setMessages(prev => {
        const errorId = `error-${nextItem.requestId}`;
        if (prev.some(msg => msg.id === errorId)) return prev;
        return [
          ...prev,
          {
            id: errorId,
            role: 'assistant',
            isError: true,
            content: `Error: ${errMsg}`,
            timestamp: new Date().toISOString(),
          },
        ];
      });
    } finally {
      pendingContentRef.current.delete(nextItem.content);
      isProcessingRef.current = false;
      setIsTyping(false);
      // If items remain in queue, schedule next item cleanly after state flush
      if (!queueRef.current.isEmpty() && sessionVersionRef.current === activeSession) {
        setTimeout(() => processQueue(), 0);
      } else {
        inputRef.current?.focus();
      }
    }
  }, []);

  /**
   * Enqueues a message into the FIFO queue and starts processing.
   */
  const sendMessage = useCallback((text) => {
    const content = (text ?? input).trim();
    if (!content) return;
    if (pendingContentRef.current.has(content)) return;
    pendingContentRef.current.add(content);

    // Immediately display user message in chat with a distinct user-prefixed ID
    const requestId = crypto.randomUUID();
    const userMsg = { id: `user-${requestId}`, role: 'user', content, timestamp: new Date().toISOString() };
    setMessages(prev => [...prev, userMsg]);
    setInput('');

    // Enqueue message payload into MessageQueue
    queueRef.current.enqueue({ id: userMsg.id, requestId, content });
    setQueueCount(queueRef.current.size);

    // Trigger queue processor
    processQueue();
  }, [input, processQueue]);

  const handleKey = e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); } };

  const handleClear = () => {
    sessionVersionRef.current += 1;
    queueRef.current.clear();
    pendingContentRef.current.clear();
    isProcessingRef.current = false;
    setMessages([]);
    setQueueCount(0);
    setIsTyping(false);
    setError(null);
  };


  return (
    <div style={{ display: 'flex', gap: 'var(--space-4)', height: 'calc(100vh - 140px)', minHeight: 500 }}>
      {/* Chat area */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}>
        <div className="card" style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', padding: 0 }}>
          {/* Header */}
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--border)', display: 'flex', alignItems: 'center', gap: 12, flexShrink: 0 }}>
            <div style={{ width: 36, height: 36, borderRadius: 'var(--radius-md)', background: 'linear-gradient(135deg,#0ea5e9,#22c55e)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              <Bot size={18} color="white" />
            </div>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 700, fontSize: 'var(--text-sm)', color: 'var(--text-primary)' }}>AirHealth AI Assistant</div>
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--success)', display: 'flex', alignItems: 'center', gap: 6 }}>
                <div style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--success)' }} />
                Powered by Gemini &bull; Context: {city || 'Global'}
              </div>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              {queueCount > 0 && (
                <div style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 5,
                  padding: '3px 8px',
                  borderRadius: 'var(--radius-full)',
                  background: 'rgba(14,165,233,0.15)',
                  border: '1px solid rgba(14,165,233,0.3)',
                  color: 'var(--primary)',
                  fontSize: 'var(--text-xs)',
                  fontWeight: 600,
                }} title="Messages waiting in FIFO processing queue">
                  <Layers size={12} />
                  <span>Queue: {queueCount}</span>
                </div>
              )}
              {messages.length > 0 && (
                <button className="btn btn-ghost btn-sm" onClick={handleClear} aria-label="Clear conversation">
                  <RotateCcw size={14} /> Clear
                </button>
              )}
            </div>
          </div>

          {/* Messages */}
          <div style={{ flex: 1, overflowY: 'auto', padding: '8px 0' }}>
            {messages.length === 0 ? (
              <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
                height: '100%', gap: 16, padding: 'var(--space-8)', textAlign: 'center' }}>
                <div style={{ width: 64, height: 64, borderRadius: '50%', background: 'linear-gradient(135deg,#0ea5e9,#22c55e)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <Wind size={28} color="white" />
                </div>
                <div>
                  <h3 style={{ fontWeight: 700, fontSize: 'var(--text-lg)', color: 'var(--text-primary)', margin: '0 0 8px' }}>Ask about air quality</h3>
                  <p style={{ fontSize: 'var(--text-sm)', color: 'var(--text-secondary)', maxWidth: 340 }}>
                    Powered by Gemini with live data context for {city}. Ask anything about air quality, health impacts, or pollutants.
                  </p>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'center', maxWidth: 480 }}>
                  {suggestions.slice(0, 4).map(s => (
                    <button key={s} className="btn btn-secondary btn-sm"
                      style={{ fontSize: 'var(--text-xs)', borderRadius: 'var(--radius-full)' }}
                      onClick={() => sendMessage(s)}>{s}</button>
                  ))}
                </div>
              </div>
            ) : (
              <>
                {messages.map(msg => <Message key={msg.id} msg={msg} />)}
                {isTyping && <TypingIndicator />}
                {error && (
                  <div style={{ margin: '8px 16px', padding: '10px 14px', background: 'var(--danger-light)',
                    color: 'var(--danger-dark)', borderRadius: 'var(--radius-md)', fontSize: 'var(--text-xs)' }}>
                    {error}
                  </div>
                )}
              </>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Input */}
          <div style={{ padding: '12px 16px', borderTop: '1px solid var(--border)', display: 'flex', gap: 10, flexShrink: 0 }}>
            <textarea ref={inputRef} value={input} onChange={e => setInput(e.target.value)} onKeyDown={handleKey}
              placeholder={`Ask about air quality in ${city}...`} rows={1} aria-label="Message input"
              style={{ flex: 1, resize: 'none', padding: '10px 12px', fontFamily: 'var(--font-sans)',
                fontSize: 'var(--text-sm)', color: 'var(--text-primary)', background: 'var(--bg-surface-2)',
                border: '1px solid var(--border)', borderRadius: 'var(--radius-md)', outline: 'none',
                lineHeight: 1.5, maxHeight: 120, overflowY: 'auto' }}
              onFocus={e => { e.target.style.borderColor = 'var(--border-focus)'; e.target.style.boxShadow = '0 0 0 3px rgba(14,165,233,0.12)'; }}
              onBlur={e  => { e.target.style.borderColor = 'var(--border)';       e.target.style.boxShadow = 'none'; }} />
            <button className="btn btn-primary btn-md" onClick={() => sendMessage()} disabled={!input.trim()}
              aria-label="Send message" style={{ alignSelf: 'flex-end', padding: '10px 16px' }}>
              <Send size={16} />
            </button>
          </div>
        </div>
      </div>

      {/* Suggestions sidebar */}
      <div className="ai-suggestions-panel" style={{ width: 240, flexShrink: 0, display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        <div className="card card-pad">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12 }}>
            <Sparkles size={16} color="var(--primary)" />
            <span style={{ fontWeight: 700, fontSize: 'var(--text-sm)', color: 'var(--text-primary)' }}>Suggested Questions</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {suggestions.map(s => (
              <button key={s} onClick={() => sendMessage(s)}
                style={{ padding: '8px 10px', background: 'var(--bg-surface-2)', border: '1px solid var(--border)',
                  borderRadius: 'var(--radius-md)', fontSize: 'var(--text-xs)', color: 'var(--text-secondary)',
                  textAlign: 'left', cursor: 'pointer', lineHeight: 1.4, transition: 'all var(--transition-fast)' }}
                onMouseEnter={e => { e.currentTarget.style.borderColor = 'var(--primary)'; e.currentTarget.style.color = 'var(--primary)'; }}
                onMouseLeave={e => { e.currentTarget.style.borderColor = 'var(--border)';  e.currentTarget.style.color = 'var(--text-secondary)'; }}>
                {s}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
