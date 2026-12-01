import React from 'react';
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';

const ICON_MAP = {
  error: AlertCircle,
  success: CheckCircle2,
  info: Info,
};

const ToastContainer = ({ toasts, onDismiss }) => {
  if (!toasts || toasts.length === 0) return null;

  return (
    <div className="toast-container" role="status" aria-live="polite">
      {toasts.map((toast) => {
        const Icon = ICON_MAP[toast.type] || Info;
        return (
          <div key={toast.id} className={`toast-item toast-item--${toast.type || 'info'}`}>
            <Icon size={16} className="toast-icon" />
            <span className="toast-message">{toast.message}</span>
            <button
              type="button"
              className="toast-close"
              onClick={() => onDismiss(toast.id)}
              aria-label="Dismiss notification"
            >
              <X size={14} />
            </button>
          </div>
        );
      })}
    </div>
  );
};

export default ToastContainer;
