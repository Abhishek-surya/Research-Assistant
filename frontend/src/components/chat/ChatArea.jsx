import React, { useState, useRef, useEffect } from 'react';
import {
  Send,
  Sparkles,
  Paperclip,
  Loader2,
  FileText,
  Link as LinkIcon,
  Globe,
  X,
  Menu,
  Copy,
  Check,
  RotateCcw,
  AlertTriangle,
  MessageSquarePlus,
  UploadCloud,
} from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import { auth } from '../../config/firebase';
import { API_BASE_URL } from '../../config/api';

const MAX_UPLOAD_MB = 20;

const STARTER_PROMPTS = [
  {
    title: 'Summarize a document',
    prompt: 'Summarize the key points and takeaways from my most recent document.',
  },
  {
    title: 'Extract action items',
    prompt: 'List all main steps, requirements, or recommendations in this document.',
  },
  {
    title: 'Research a topic online',
    prompt: 'What are the latest best practices for retrieval-augmented generation?',
  },
];

const CodeBlock = ({ inline, className, children, ...props }) => {
  const [copied, setCopied] = useState(false);
  const match = /language-(\w+)/.exec(className || '');
  const codeText = String(children).replace(/\n$/, '');

  if (inline || (!match && !codeText.includes('\n'))) {
    return (
      <code className="inline-code" {...props}>
        {children}
      </code>
    );
  }

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(codeText);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore clipboard errors
    }
  };

  return (
    <div className="code-block-wrapper">
      <div className="code-block-header">
        <span className="code-lang">{match ? match[1] : 'code'}</span>
        <button type="button" className="copy-code-btn" onClick={handleCopy}>
          {copied ? <Check size={12} /> : <Copy size={12} />}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <pre className="code-pre">
        <code className={className} {...props}>
          {codeText}
        </code>
      </pre>
    </div>
  );
};

const MARKDOWN_COMPONENTS = {
  code: CodeBlock,
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer" className="md-link">
      {children}
    </a>
  ),
};

const ChatArea = ({
  messages,
  messagesLoading,
  isSending,
  attachment,
  setAttachment,
  onSendMessage,
  onRetryMessage,
  onNewChat,
  onOpenSidebar,
  onDocumentAdded,
  onNotify,
}) => {
  const [input, setInput] = useState('');
  const [showUrlInput, setShowUrlInput] = useState(false);
  const [urlInput, setUrlInput] = useState('');
  const [isUploading, setIsUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState('');
  const [isDragging, setIsDragging] = useState(false);
  const [copiedMsgId, setCopiedMsgId] = useState(null);

  const endOfMessagesRef = useRef(null);
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);

  useEffect(() => {
    endOfMessagesRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const uploadFile = async (file) => {
    if (!file) return;
    if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
      onNotify?.(`File exceeds the ${MAX_UPLOAD_MB} MB limit.`, 'error');
      return;
    }

    setIsUploading(true);
    setUploadStatus(`Uploading ${file.name}...`);
    try {
      const token = await auth.currentUser.getIdToken();
      const formData = new FormData();
      formData.append('document', file);
      const response = await fetch(`${API_BASE_URL}/upload`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: formData,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Upload failed');

      setAttachment({
        name: data.filename || file.name,
        filename: data.filename || file.name,
        type: 'file',
        text: null,
      });
      onNotify?.(`Uploaded "${file.name}" (${data.chunk_count} chunks).`, 'success');
      onDocumentAdded?.();
    } catch (error) {
      onNotify?.(`Upload failed: ${error.message}`, 'error');
    } finally {
      setIsUploading(false);
      setUploadStatus('');
    }
  };

  const handleFileInputChange = (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (file) uploadFile(file);
  };

  const handleAddUrl = async (e) => {
    e.preventDefault();
    const trimmed = urlInput.trim();
    if (!trimmed) return;

    setShowUrlInput(false);
    setIsUploading(true);
    setUploadStatus('Scraping web page...');

    try {
      const token = await auth.currentUser.getIdToken();
      const response = await fetch(`${API_BASE_URL}/scrape`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ url: trimmed }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Scraping failed');

      setAttachment({
        name: data.title || trimmed,
        url: data.url || trimmed,
        filename: data.filename,
        type: 'link',
        text: null,
      });
      setUrlInput('');
      onNotify?.(`Scraped "${data.title || trimmed}" (${data.chunk_count} chunks).`, 'success');
      onDocumentAdded?.();
    } catch (error) {
      onNotify?.(`Scraping failed: ${error.message}`, 'error');
    } finally {
      setIsUploading(false);
      setUploadStatus('');
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (isUploading || isSending) return;
    if (!input.trim() && !attachment) return;

    const currentText = input.trim();
    const currentAttachment = attachment;
    setInput('');
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
    }

    const ok = await onSendMessage(currentText, currentAttachment);
    if (ok) {
      setAttachment(null);
    } else if (!currentAttachment) {
      // keep attachment if it was attached before failure
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  const handleCopyMessage = async (msgId, text) => {
    try {
      await navigator.clipboard.writeText(text || '');
      setCopiedMsgId(msgId);
      setTimeout(() => setCopiedMsgId(null), 1800);
    } catch {
      // ignore clipboard errors
    }
  };

  const handleDragOver = (e) => {
    e.preventDefault();
    if (!isUploading) setIsDragging(true);
  };

  const handleDragLeave = (e) => {
    if (e.currentTarget.contains(e.relatedTarget)) return;
    setIsDragging(false);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setIsDragging(false);
    if (isUploading) return;
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadFile(file);
  };

  return (
    <main
      className="chat-container"
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isDragging && (
        <div className="drop-overlay">
          <div className="drop-overlay-card">
            <UploadCloud size={36} />
            <h3>Drop document to upload</h3>
            <p>Supports PDF, TXT, Markdown, and HTML (up to {MAX_UPLOAD_MB} MB)</p>
          </div>
        </div>
      )}

      <div className="chat-inner">
        <header className="chat-header">
          <div className="chat-header-left">
            <button
              type="button"
              className="mobile-menu-btn"
              onClick={onOpenSidebar}
              aria-label="Open sidebar"
            >
              <Menu size={20} />
            </button>
            <div className="header-brand">
              <Sparkles size={16} className="header-brand-icon" />
              <h1>AI Research Assistant</h1>
            </div>
          </div>

          <button
            type="button"
            className="mobile-new-chat-btn"
            onClick={onNewChat}
            title="New Chat"
          >
            <MessageSquarePlus size={18} />
          </button>
        </header>

        <div className="messages-area">
          {messagesLoading ? (
            <div className="messages-loading-state">
              <Loader2 size={24} className="spin" />
              <span>Loading conversation...</span>
            </div>
          ) : messages.length === 0 ? (
            <div className="welcome-empty-state">
              <div className="welcome-badge">
                <Sparkles size={26} />
              </div>
              <h2>What would you like to research?</h2>
              <p>
                Ask questions across your uploaded documents, attach a file, scrape a webpage,
                or search the live web.
              </p>

              <div className="starter-grid">
                {STARTER_PROMPTS.map((item) => (
                  <button
                    key={item.title}
                    type="button"
                    className="starter-card"
                    onClick={() => {
                      setInput(item.prompt);
                      textareaRef.current?.focus();
                    }}
                  >
                    <span className="starter-card-title">{item.title}</span>
                    <span className="starter-card-desc">{item.prompt}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => (
              <div key={msg.id} className={`message ${msg.sender}`}>
                <div className={`message-content ${msg.isError ? 'message-content--error' : ''}`}>
                  {msg.sender === 'ai' && msg.isLoading ? (
                    <div className="loading-bubble">
                      <Loader2 size={15} className="spin" />
                      <span>{msg.text}</span>
                      <span className="typing-indicator">
                        <span>.</span>
                        <span>.</span>
                        <span>.</span>
                      </span>
                    </div>
                  ) : msg.sender === 'ai' && msg.isError ? (
                    <div className="error-bubble">
                      <div className="error-bubble-header">
                        <AlertTriangle size={16} />
                        <span>Request Failed</span>
                      </div>
                      <p className="error-bubble-text">{msg.text}</p>
                      {msg.retryPayload && (
                        <button
                          type="button"
                          className="retry-msg-btn"
                          onClick={() => onRetryMessage?.(msg.id, msg.retryPayload)}
                          disabled={isSending}
                        >
                          <RotateCcw size={13} />
                          <span>Retry</span>
                        </button>
                      )}
                    </div>
                  ) : msg.sender === 'ai' ? (
                    <>
                      <div className="markdown-prose">
                        <ReactMarkdown components={MARKDOWN_COMPONENTS}>
                          {msg.text}
                        </ReactMarkdown>
                      </div>

                      <div className="ai-message-footer">
                        {msg.contextChunks && msg.contextChunks.length > 0 && (() => {
                          const seen = new Set();
                          const uniqueSources = msg.contextChunks.filter((s) => {
                            const key = s.document_name;
                            if (seen.has(key)) return false;
                            seen.add(key);
                            return true;
                          });
                          return (
                            <div className="source-citations">
                              <span className="source-label">Sources:</span>
                              {uniqueSources.map((source, idx) => {
                                const isWeb = source.doc_type === 'web' && source.source_url;
                                const isGoogle = source.is_google;
                                const isSummary = source.is_summary;

                                if (isGoogle) {
                                  return (
                                    <span key={idx} className="source-tag source-tag--web">
                                      <Globe size={11} />
                                      Google Search
                                    </span>
                                  );
                                }
                                if (isWeb) {
                                  return (
                                    <a
                                      key={idx}
                                      className="source-tag source-tag--web"
                                      href={source.source_url}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      title={source.source_url}
                                    >
                                      <Globe size={11} />
                                      {source.document_name || source.source_url}
                                    </a>
                                  );
                                }
                                const pageLabel =
                                  !isSummary && source.page_number
                                    ? ` · p.${source.page_number}`
                                    : '';
                                return (
                                  <span
                                    key={idx}
                                    className="source-tag source-tag--doc"
                                    title={source.document_name}
                                  >
                                    <FileText size={11} />
                                    {source.document_name}
                                    {pageLabel}
                                  </span>
                                );
                              })}
                            </div>
                          );
                        })()}

                        <button
                          type="button"
                          className="copy-msg-btn"
                          onClick={() => handleCopyMessage(msg.id, msg.text)}
                          title="Copy response"
                        >
                          {copiedMsgId === msg.id ? <Check size={13} /> : <Copy size={13} />}
                          <span>{copiedMsgId === msg.id ? 'Copied' : 'Copy'}</span>
                        </button>
                      </div>
                    </>
                  ) : (
                    <div className="user-message-content">
                      {msg.attachment && (
                        <div className="message-attachment-badge">
                          {msg.attachment.type === 'link' ? (
                            <Globe size={13} />
                          ) : (
                            <FileText size={13} />
                          )}
                          <span>{msg.attachment.name}</span>
                        </div>
                      )}
                      {msg.text && <div className="user-message-text">{msg.text}</div>}
                    </div>
                  )}
                </div>
              </div>
            ))
          )}
          <div ref={endOfMessagesRef} />
        </div>

        <div className="input-container">
          {attachment && (
            <div className="attachment-preview">
              {attachment.type === 'link' ? <Globe size={15} /> : <FileText size={15} />}
              <span className="attachment-preview-name">{attachment.name}</span>
              <button
                type="button"
                onClick={() => setAttachment(null)}
                aria-label="Remove attachment"
              >
                <X size={14} />
              </button>
            </div>
          )}

          {showUrlInput && (
            <form onSubmit={handleAddUrl} className="url-input-popover glass-panel">
              <Globe size={15} className="url-popover-icon" />
              <input
                type="url"
                placeholder="https://example.com/article"
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                autoFocus
              />
              <button type="submit" className="primary-sm">
                Scrape
              </button>
              <button
                type="button"
                onClick={() => setShowUrlInput(false)}
                className="close-sm"
                aria-label="Close URL input"
              >
                <X size={15} />
              </button>
            </form>
          )}

          <form onSubmit={handleSubmit} className="input-box glass-panel">
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileInputChange}
              accept=".pdf,.txt,.md,.html,.htm"
              style={{ display: 'none' }}
            />
            <div className="attach-actions">
              <button
                type="button"
                className="attach-btn"
                onClick={() => fileInputRef.current?.click()}
                disabled={isUploading || isSending}
                title="Upload PDF, TXT, MD, or HTML"
              >
                {isUploading && uploadStatus.includes('Uploading') ? (
                  <Loader2 size={18} className="spin" />
                ) : (
                  <Paperclip size={18} />
                )}
              </button>
              <button
                type="button"
                className="attach-btn"
                onClick={() => setShowUrlInput((prev) => !prev)}
                disabled={isUploading || isSending}
                title="Scrape Web URL"
              >
                {isUploading && uploadStatus.includes('Scraping') ? (
                  <Loader2 size={18} className="spin" />
                ) : (
                  <LinkIcon size={18} />
                )}
              </button>
            </div>

            <textarea
              ref={textareaRef}
              className="chat-input"
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                e.target.style.height = 'auto';
                e.target.style.height = `${Math.min(e.target.scrollHeight, 140)}px`;
              }}
              onKeyDown={handleKeyDown}
              placeholder={
                isUploading
                  ? uploadStatus
                  : attachment
                  ? `Ask about ${attachment.name}...`
                  : 'Message AI Research Assistant...'
              }
              rows={1}
              disabled={isUploading}
            />

            <button
              type="submit"
              className="send-btn"
              disabled={(!input.trim() && !attachment) || isUploading || isSending}
              aria-label="Send message"
            >
              {isSending ? <Loader2 size={16} className="spin" /> : <Send size={16} />}
            </button>
          </form>
        </div>
      </div>
    </main>
  );
};

export default ChatArea;
