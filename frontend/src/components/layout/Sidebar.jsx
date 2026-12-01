import React, { useState } from 'react';
import {
  MessageSquarePlus,
  MessageSquare,
  LogOut,
  Loader2,
  Trash2,
  X,
  Check,
} from 'lucide-react';
import { auth } from '../../config/firebase';
import { signOut } from 'firebase/auth';
import DocumentWidget from './DocumentWidget';

const Sidebar = ({
  user,
  refreshTrigger,
  chatSessions,
  sessionsLoading,
  activeSessionId,
  activeAttachmentFilename,
  isOpen,
  onClose,
  onSelectSession,
  onNewChat,
  onDeleteSession,
  onSelectDocument,
  onNotify,
}) => {
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [avatarBroken, setAvatarBroken] = useState(false);

  const handleLogout = () => {
    signOut(auth);
  };

  const initials = (user?.displayName || user?.email || 'U')
    .trim()
    .charAt(0)
    .toUpperCase();

  return (
    <aside className={`sidebar glass-panel ${isOpen ? 'sidebar--open' : ''}`}>
      <div className="sidebar-top">
        <button className="new-chat-btn primary" onClick={onNewChat}>
          <MessageSquarePlus size={18} />
          <span>New Chat</span>
        </button>
        <button
          type="button"
          className="sidebar-close-btn"
          onClick={onClose}
          aria-label="Close sidebar"
        >
          <X size={18} />
        </button>
      </div>

      <div className="sidebar-section-label">Recent Chats</div>
      <div className="history-list">
        {sessionsLoading ? (
          <div className="sidebar-loader">
            <Loader2 size={18} className="spin" />
          </div>
        ) : chatSessions.length === 0 ? (
          <p className="empty-sidebar-text">No past chats yet.</p>
        ) : (
          chatSessions.map((session) => {
            const isConfirming = confirmDeleteId === session.session_id;
            return (
              <div
                key={session.session_id}
                className={`history-item ${session.session_id === activeSessionId ? 'active' : ''}`}
                onClick={() => onSelectSession(session.session_id)}
                title={session.title}
              >
                <MessageSquare size={15} className="history-icon" />
                <span className="history-title">{session.title}</span>

                {isConfirming ? (
                  <div
                    className="inline-confirm"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <button
                      type="button"
                      className="confirm-yes"
                      title="Confirm delete"
                      onClick={() => {
                        setConfirmDeleteId(null);
                        onDeleteSession(session.session_id);
                      }}
                    >
                      <Check size={13} />
                    </button>
                    <button
                      type="button"
                      className="confirm-no"
                      title="Cancel"
                      onClick={() => setConfirmDeleteId(null)}
                    >
                      <X size={13} />
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="delete-session-btn"
                    title="Delete chat"
                    onClick={(e) => {
                      e.stopPropagation();
                      setConfirmDeleteId(session.session_id);
                    }}
                  >
                    <Trash2 size={14} />
                  </button>
                )}
              </div>
            );
          })
        )}
      </div>

      <DocumentWidget
        refreshTrigger={refreshTrigger}
        activeAttachmentFilename={activeAttachmentFilename}
        onSelectDocument={onSelectDocument}
        onNotify={onNotify}
      />

      <div className="user-profile-block">
        <div className="user-info">
          {user?.photoURL && !avatarBroken ? (
            <img
              src={user.photoURL}
              alt={user?.displayName || 'User'}
              className="profile-pic"
              onError={() => setAvatarBroken(true)}
            />
          ) : (
            <div className="profile-avatar-fallback">{initials}</div>
          )}
          <div className="user-details">
            <span className="user-name">{user?.displayName || 'User'}</span>
            <span className="user-email">{user?.email}</span>
          </div>
        </div>
        <button className="logout-btn" onClick={handleLogout} title="Sign Out">
          <LogOut size={17} />
        </button>
      </div>
    </aside>
  );
};

export default Sidebar;
