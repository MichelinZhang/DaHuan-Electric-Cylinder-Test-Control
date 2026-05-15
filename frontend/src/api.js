export const getBackendBaseUrl = () => {
  if (typeof window === 'undefined') return '';
  const stored = String(window.localStorage?.getItem('tube_backend_base_url') || '').trim();
  if (stored) return stored.replace(/\/+$/, '');
  if (window.location.protocol === 'file:') return 'http://localhost:8000';
  return `${window.location.protocol}//${window.location.host}`;
};

export const apiUrl = (path) => {
  const p = String(path || '');
  if (/^https?:\/\//i.test(p)) return p;
  const base = getBackendBaseUrl();
  if (!base) return p;
  return `${base}${p.startsWith('/') ? '' : '/'}${p}`;
};

export const wsUrl = (path = '/ws') => {
  const base = getBackendBaseUrl();
  if (!base) return path;
  return base.replace(/^http/i, 'ws') + (path.startsWith('/') ? path : `/${path}`);
};

export const apiFetch = (path, options = {}) => {
  const url = apiUrl(path);
  return fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
};
