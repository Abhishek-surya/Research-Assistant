import React, { useState, useEffect, useCallback } from 'react';
import { auth } from '../../config/firebase';
import { API_BASE_URL } from '../../config/api';
import {
  FileText,
  Globe,
  Loader2,
  Trash2,
  RefreshCw,
  Zap,
  AlertTriangle,
  RotateCcw,
  Check,
  X,
} from 'lucide-react';

const DocumentWidget = ({
  refreshTrigger,
  activeAttachmentFilename,
  onSelectDocument,
  onNotify,
}) => {
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(true);
  const [deletingFile, setDeletingFile] = useState(null);
  const [confirmDeleteFile, setConfirmDeleteFile] = useState(null);
  const [retryingFile, setRetryingFile] = useState(null);
  const [syncing, setSyncing] = useState(false);

  const fetchDocuments = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const token = await auth.currentUser?.getIdToken();
      if (token) {
        const response = await fetch(`${API_BASE_URL}/documents`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (response.ok) {
          const data = await response.json();
          setDocuments(data.documents || []);
        }
      }
    } catch (err) {
      console.error('Failed to fetch documents:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (auth.currentUser) fetchDocuments();
  }, [refreshTrigger, fetchDocuments]);

  // Poll only while documents are processing
  useEffect(() => {
    const hasProcessing = documents.some((doc) => doc.status === 'processing');
    if (!hasProcessing) return undefined;

    const interval = setInterval(() => {
      fetchDocuments(true);
    }, 10000);

    return () => clearInterval(interval);
  }, [documents, fetchDocuments]);

  const forceSync = async () => {
    setSyncing(true);
    try {
      const token = await auth.currentUser?.getIdToken();
      const res = await fetch(`${API_BASE_URL}/documents/sync`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        if (data.requeued_chunks > 0) {
          onNotify?.(`Re-queued ${data.requeued_chunks} chunks for embedding.`, 'info');
        } else {
          onNotify?.('Knowledge base synced.', 'success');
        }
      }
    } catch (err) {
      console.warn('Force sync failed:', err);
      onNotify?.('Could not sync knowledge base.', 'error');
    } finally {
      await fetchDocuments(false);
      setSyncing(false);
    }
  };

  const handleRetryDoc = async (e, filename) => {
    e.stopPropagation();
    setRetryingFile(filename);
    try {
      const token = await auth.currentUser?.getIdToken();
      const response = await fetch(
        `${API_BASE_URL}/documents/${encodeURIComponent(filename)}/retry`,
        {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}` },
        }
      );
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Retry failed');
      onNotify?.(`Retrying embeddings for "${filename}".`, 'info');
      await fetchDocuments(true);
    } catch (err) {
      onNotify?.(`Retry failed: ${err.message}`, 'error');
    } finally {
      setRetryingFile(null);
    }
  };

  const handleDelete = async (filename) => {
    setConfirmDeleteFile(null);
    setDeletingFile(filename);
    try {
      const token = await auth.currentUser?.getIdToken();
      const response = await fetch(
        `${API_BASE_URL}/documents/${encodeURIComponent(filename)}`,
        {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${token}` },
        }
      );
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Delete failed');
      setDocuments((prev) => prev.filter((d) => d.filename !== filename));
      onNotify?.(`Deleted "${filename}".`, 'success');
    } catch (err) {
      onNotify?.(`Delete failed: ${err.message}`, 'error');
    } finally {
      setDeletingFile(null);
    }
  };

  const validDocuments = documents.filter(
    (d) => d.filename && !d.filename.endsWith('.summary.md')
  );
  const fileDocs = validDocuments.filter((d) => d.type !== 'web');
  const webDocs = validDocuments.filter((d) => d.type === 'web');

  const renderDocList = (docs) => (
    <div className="document-list">
      {docs.map((doc) => {
        const isAttached = activeAttachmentFilename === doc.filename;
        const isConfirming = confirmDeleteFile === doc.filename;
        const isRetrying = retryingFile === doc.filename;
        const isDeleting = deletingFile === doc.filename;

        return (
          <div
            key={doc.filename}
            className={`document-item ${isAttached ? 'document-item--active' : ''} ${
              doc.status === 'ready' ? 'document-item--clickable' : ''
            }`}
            onClick={() => onSelectDocument?.(doc)}
            title={
              doc.status === 'error'
                ? `Error: ${doc.error || 'Embedding failed'}`
                : doc.status === 'processing'
                ? 'Embedding in progress...'
                : `Click to focus "${doc.name}" in chat`
            }
          >
            {doc.type === 'web' ? (
              <Globe size={14} className="doc-icon doc-icon--web" />
            ) : (
              <FileText size={14} className="doc-icon" />
            )}

            <span className="doc-name">{doc.name}</span>

            {doc.status === 'processing' && (
              <span className="processing-badge" title="Embedding chunks in background...">
                <Loader2 size={12} className="spin" />
              </span>
            )}

            {doc.status === 'error' && (
              <div className="doc-error-actions" onClick={(e) => e.stopPropagation()}>
                <span
                  className="error-badge"
                  title={doc.error || 'Embedding failed. Click retry.'}
                >
                  <AlertTriangle size={13} />
                </span>
                <button
                  type="button"
                  className="doc-retry-btn"
                  title="Retry embedding"
                  onClick={(e) => handleRetryDoc(e, doc.filename)}
                  disabled={isRetrying}
                >
                  {isRetrying ? (
                    <Loader2 size={12} className="spin" />
                  ) : (
                    <RotateCcw size={12} />
                  )}
                </button>
              </div>
            )}

            {isConfirming ? (
              <div
                className="inline-confirm"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  className="confirm-yes"
                  title="Confirm delete"
                  onClick={() => handleDelete(doc.filename)}
                >
                  <Check size={12} />
                </button>
                <button
                  type="button"
                  className="confirm-no"
                  title="Cancel"
                  onClick={() => setConfirmDeleteFile(null)}
                >
                  <X size={12} />
                </button>
              </div>
            ) : (
              <button
                type="button"
                className="doc-delete-btn"
                title="Delete document"
                onClick={(e) => {
                  e.stopPropagation();
                  setConfirmDeleteFile(doc.filename);
                }}
                disabled={isDeleting}
              >
                {isDeleting ? (
                  <Loader2 size={13} className="spin" />
                ) : (
                  <Trash2 size={13} />
                )}
              </button>
            )}
          </div>
        );
      })}
    </div>
  );

  return (
    <div className="document-widget">
      <div className="widget-header">
        <h3 className="widget-title">Knowledge Base</h3>
        <div className="widget-actions">
          <button
            type="button"
            onClick={forceSync}
            disabled={syncing || loading}
            className="refresh-btn"
            title="Sync & retry pending embeddings"
          >
            {syncing ? <Loader2 size={13} className="spin" /> : <Zap size={13} />}
          </button>
          <button
            type="button"
            onClick={() => fetchDocuments(false)}
            disabled={loading}
            className="refresh-btn"
            title="Refresh documents"
          >
            <RefreshCw size={13} className={loading ? 'spin' : ''} />
          </button>
        </div>
      </div>

      {loading ? (
        <div className="sidebar-loader">
          <Loader2 className="spin" size={16} />
        </div>
      ) : validDocuments.length === 0 ? (
        <p className="empty-sidebar-text">
          Upload a PDF/TXT or scrape a URL to build your library.
        </p>
      ) : (
        <div className="document-groups">
          {fileDocs.length > 0 && (
            <div className="doc-group">
              <h4 className="doc-group-title">Files ({fileDocs.length})</h4>
              {renderDocList(fileDocs)}
            </div>
          )}
          {webDocs.length > 0 && (
            <div className="doc-group">
              <h4 className="doc-group-title">Web Pages ({webDocs.length})</h4>
              {renderDocList(webDocs)}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default DocumentWidget;
