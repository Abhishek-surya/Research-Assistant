import React, { useState, useEffect, useCallback } from 'react';
import { onAuthStateChanged } from 'firebase/auth';
import { auth } from './config/firebase';
import { API_BASE_URL } from './config/api';
import './App.css';
import Sidebar from './components/layout/Sidebar';
import ChatArea from './components/chat/ChatArea';
import Login from './components/auth/Login';
import ToastContainer from './components/ui/ToastContainer';

function App() {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshTrigger, setRefreshTrigger] = useState(0);

  // Chat & navigation state
  const [messages, setMessages] = useState([]);
  const [activeSessionId, setActiveSessionId] = useState(null);
  const [chatSessions, setChatSessions] = useState([]);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [isSending, setIsSending] = useState(false);

  // Mobile drawer & selected document from Knowledge Base
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [attachment, setAttachment] = useState(null);

  // Toast notifications
  const [toasts, setToasts] = useState([]);

  const addToast = useCallback((message, type = 'info') => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev, { id, message, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4500);
  }, []);

  const dismissToast = useCallback((id) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  useEffect(() => {
    const unsubscribe = onAuthStateChanged(auth, (currentUser) => {
      setUser(currentUser);
      setLoading(false);
    });
    return () => unsubscribe();
  }, []);

  const fetchSessions = useCallback(async () => {
    if (!auth.currentUser) return;
    setSessionsLoading(true);
    try {
      const token = await auth.currentUser.getIdToken();
      const res = await fetch(`${API_BASE_URL}/chats`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) throw new Error('Failed to fetch sessions');
      const data = await res.json();
      setChatSessions(data.sessions || []);
    } catch (err) {
      console.error('Failed to load chat sessions:', err);
    } finally {
      setSessionsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user) fetchSessions();
  }, [user, fetchSessions]);

  const handleSelectSession = async (sessionId) => {
    setSidebarOpen(false);
    if (sessionId === activeSessionId) return;
    setMessagesLoading(true);
    setMessages([]);
    try {
      const token = await auth.currentUser.getIdToken();
      const res = await fetch(`${API_BASE_URL}/chats/${sessionId}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) throw new Error('Failed to load session');
      const data = await res.json();

      const loaded = [];
      (data.messages || []).forEach((turn, idx) => {
        loaded.push({
          id: `${sessionId}-q-${idx}`,
          sender: 'user',
          text: turn.query || '',
          attachment: turn.attachment || null,
        });
        loaded.push({
          id: `${sessionId}-a-${idx}`,
          sender: 'ai',
          text: turn.reply || 'No response recorded.',
          contextChunks: turn.sources || [],
          isLoading: false,
        });
      });

      setMessages(loaded);
      setActiveSessionId(sessionId);
    } catch (err) {
      console.error('Failed to load session messages:', err);
      addToast('Could not load conversation history.', 'error');
    } finally {
      setMessagesLoading(false);
    }
  };

  const handleNewChat = () => {
    setMessages([]);
    setActiveSessionId(null);
    setAttachment(null);
    setSidebarOpen(false);
  };

  const handleDeleteSession = async (sessionId) => {
    try {
      const token = await auth.currentUser.getIdToken();
      const response = await fetch(`${API_BASE_URL}/chats/${sessionId}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) {
        throw new Error('Failed to delete session');
      }

      setChatSessions((prev) => prev.filter((s) => s.session_id !== sessionId));

      if (activeSessionId === sessionId) {
        setMessages([]);
        setActiveSessionId(null);
      }
      addToast('Chat deleted.', 'success');
    } catch (err) {
      console.error('Failed to delete session:', err);
      addToast('Could not delete chat session.', 'error');
    }
  };

  const handleSelectDocument = (doc) => {
    if (doc.status !== 'ready') {
      addToast(
        doc.status === 'processing'
          ? 'This document is still indexing. Please wait a moment.'
          : 'This document failed indexing. Retry embedding first.',
        'info'
      );
      return;
    }
    setAttachment({
      name: doc.name || doc.filename,
      filename: doc.filename,
      type: doc.type === 'web' ? 'link' : 'file',
      url: doc.source_url || null,
      text: null,
    });
    setSidebarOpen(false);
    addToast(`Focused "${doc.name || doc.filename}" in chat.`, 'info');
  };

  const sendChatRequest = async (text, msgAttachment, loadingId) => {
    setIsSending(true);
    try {
      const token = await auth.currentUser.getIdToken();
      const response = await fetch(`${API_BASE_URL}/chat`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          message: text || '',
          session_id: activeSessionId,
          active_context: msgAttachment ? msgAttachment.text : null,
          attachment_meta: msgAttachment
            ? {
                name: msgAttachment.name,
                type: msgAttachment.type,
                filename: msgAttachment.filename || msgAttachment.name,
              }
            : null,
        }),
      });

      let data = {};
      try {
        data = await response.json();
      } catch {
        data = {};
      }

      if (!response.ok) {
        throw new Error(data.detail || `Server error (${response.status})`);
      }

      if (data.session_id && !activeSessionId) {
        setActiveSessionId(data.session_id);
        fetchSessions();
      }

      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === loadingId
            ? {
                id: loadingId,
                sender: 'ai',
                text: data.reply,
                contextChunks: data.context_chunks || [],
                isLoading: false,
                isError: false,
              }
            : msg
        )
      );
      return true;
    } catch (error) {
      console.error('Chat error:', error);
      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === loadingId
            ? {
                id: loadingId,
                sender: 'ai',
                text: error.message || 'Something went wrong while generating a response.',
                isLoading: false,
                isError: true,
                retryPayload: { text, attachment: msgAttachment },
              }
            : msg
        )
      );
      return false;
    } finally {
      setIsSending(false);
    }
  };

  const handleSendMessage = async (text, msgAttachment = null) => {
    if (isSending) return false;

    const userMsg = {
      id: `${Date.now()}`,
      sender: 'user',
      text: text || '',
      attachment: msgAttachment
        ? {
            name: msgAttachment.name,
            type: msgAttachment.type,
            filename: msgAttachment.filename,
          }
        : null,
    };

    const loadingId = `${Date.now() + 1}`;
    setMessages((prev) => [
      ...prev,
      userMsg,
      {
        id: loadingId,
        sender: 'ai',
        text: msgAttachment
          ? `Analyzing ${msgAttachment.name}`
          : 'Searching knowledge base',
        isLoading: true,
      },
    ]);

    return sendChatRequest(text, msgAttachment, loadingId);
  };

  const handleRetryMessage = async (errorMsgId, retryPayload) => {
    if (isSending || !retryPayload) return;
    setMessages((prev) =>
      prev.map((msg) =>
        msg.id === errorMsgId
          ? {
              ...msg,
              text: 'Retrying request',
              isLoading: true,
              isError: false,
            }
          : msg
      )
    );
    await sendChatRequest(retryPayload.text, retryPayload.attachment, errorMsgId);
  };

  if (loading) {
    return (
      <div className="app-loading">
        <div className="loading-spinner" />
        <span>Loading workspace...</span>
      </div>
    );
  }

  if (!user) {
    return <Login />;
  }

  return (
    <div className="app-container">
      {sidebarOpen && (
        <div
          className="sidebar-backdrop"
          onClick={() => setSidebarOpen(false)}
          aria-hidden="true"
        />
      )}

      <Sidebar
        user={user}
        refreshTrigger={refreshTrigger}
        chatSessions={chatSessions}
        sessionsLoading={sessionsLoading}
        activeSessionId={activeSessionId}
        activeAttachmentFilename={attachment?.filename || null}
        isOpen={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onSelectSession={handleSelectSession}
        onNewChat={handleNewChat}
        onDeleteSession={handleDeleteSession}
        onSelectDocument={handleSelectDocument}
        onNotify={addToast}
      />

      <ChatArea
        messages={messages}
        messagesLoading={messagesLoading}
        isSending={isSending}
        attachment={attachment}
        setAttachment={setAttachment}
        onSendMessage={handleSendMessage}
        onRetryMessage={handleRetryMessage}
        onNewChat={handleNewChat}
        onOpenSidebar={() => setSidebarOpen(true)}
        onDocumentAdded={() => setRefreshTrigger((p) => p + 1)}
        onNotify={addToast}
      />

      <ToastContainer toasts={toasts} onDismiss={dismissToast} />
    </div>
  );
}

export default App;
