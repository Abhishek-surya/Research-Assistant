const DEFAULT_PROD_API = 'https://research-assistant-rt49.onrender.com/api';

export const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ||
  (import.meta.env.DEV ? 'http://localhost:8000/api' : DEFAULT_PROD_API);
