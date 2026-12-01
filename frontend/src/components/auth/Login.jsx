import React, { useState } from 'react';
import { signInWithPopup } from 'firebase/auth';
import { auth, googleProvider } from '../../config/firebase';
import { Sparkles, LogIn, Loader2, AlertCircle } from 'lucide-react';

const Login = () => {
  const [signingIn, setSigningIn] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  const handleGoogleSignIn = async () => {
    setSigningIn(true);
    setErrorMsg('');
    try {
      await signInWithPopup(auth, googleProvider);
    } catch (error) {
      console.error('Error signing in with Google:', error);
      setErrorMsg(
        error?.code === 'auth/popup-closed-by-user'
          ? 'Sign-in popup was closed. Please try again.'
          : 'Failed to sign in with Google. Please check your popup blocker and try again.'
      );
    } finally {
      setSigningIn(false);
    }
  };

  return (
    <div className="login-container">
      <div className="login-box glass-panel">
        <div className="login-header">
          <div className="logo-pulse">
            <Sparkles size={36} color="white" />
          </div>
          <h1>AI Research Assistant</h1>
          <p>
            Upload PDFs, text notes, or web articles and get grounded answers with verified citations.
          </p>
        </div>

        {errorMsg && (
          <div className="login-error" role="alert">
            <AlertCircle size={16} />
            <span>{errorMsg}</span>
          </div>
        )}

        <button
          className="google-btn"
          onClick={handleGoogleSignIn}
          disabled={signingIn}
        >
          {signingIn ? (
            <Loader2 size={20} className="spin" />
          ) : (
            <img
              src="https://www.gstatic.com/firebasejs/ui/2.0.0/images/auth/google.svg"
              alt="Google logo"
              className="google-icon"
            />
          )}
          <span>{signingIn ? 'Signing in...' : 'Sign in with Google'}</span>
          {!signingIn && <LogIn size={18} className="login-icon" />}
        </button>
      </div>
    </div>
  );
};

export default Login;
