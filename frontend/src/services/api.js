import axios from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_URL || '/api';

const api = axios.create({
  baseURL: API_BASE_URL,
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response && error.response.status === 401) {
      localStorage.removeItem('token');
      const isLoginRequest = error.config && error.config.url && error.config.url.includes('/auth/login');
      const isLoginPage = window.location.pathname === '/login';
      if (!isLoginRequest && !isLoginPage) {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);


// Simple In-Memory Cache for ultra-fast page loads
const cache = new Map();
export const clearApiCache = () => cache.clear();

const getCached = async (url) => {
    if (cache.has(url)) {
        // Return a clone to prevent accidental mutations by components
        return { data: JSON.parse(JSON.stringify(cache.get(url))) };
    }
    const response = await api.get(url);
    cache.set(url, response.data);
    return response;
};

const withCacheClear = (requestPromise) => {
    return requestPromise.then(res => {
        clearApiCache();
        return res;
    });
};

export const authAPI = {
  login: (email, password) => api.post('/auth/login', new URLSearchParams({ username: email, password })),
  register: (data) => api.post('/auth/register', data),
  getCurrentUser: () => api.get('/auth/me'),
  changePassword: (data) => api.post('/auth/change-password', data),
  createFaculty: (data) => api.post('/auth/faculty', data),
  getFacultyAccounts: () => api.get('/auth/faculty'),
  deleteFacultyAccount: (id) => api.delete(`/auth/faculty/${id}`),
};

export const batchAPI = {
  getAll: () => getCached('/batches'),
  create: (data) => withCacheClear(api.post('/batches', data)),
  update: (id, data) => withCacheClear(api.put(`/batches/${id}`, data)),
  delete: (id) => withCacheClear(api.delete(`/batches/${id}`))
};

export const departmentAPI = {
  getAll: () => getCached('/departments'),
  create: (data) => withCacheClear(api.post('/departments', data)),
  update: (id, data) => withCacheClear(api.put(`/departments/${id}`, data)),
  delete: (id) => withCacheClear(api.delete(`/departments/${id}`))
};

export const classAPI = {
  getAll: () => getCached('/classes'),
  create: (data) => withCacheClear(api.post('/classes', data)),
  update: (id, data) => withCacheClear(api.put(`/classes/${id}`, data)),
  delete: (id) => withCacheClear(api.delete(`/classes/${id}`))
};

export const roomAPI = {
  getAll: () => getCached('/rooms'),
  create: (data) => withCacheClear(api.post('/rooms', data)),
  update: (id, data) => withCacheClear(api.put(`/rooms/${id}`, data)),
  delete: (id) => withCacheClear(api.delete(`/rooms/${id}`))
};

export const subjectAPI = {
  getAll: () => getCached('/subjects'),
  create: (data) => withCacheClear(api.post('/subjects', data)),
  update: (id, data) => withCacheClear(api.put(`/subjects/${id}`, data)),
  map: (id, data) => withCacheClear(api.post(`/subjects/${id}/map`, data)),
  delete: (id) => withCacheClear(api.delete(`/subjects/${id}`))
};

export const facultyAPI = {
  getAll: () => getCached('/faculty'),
  create: (data) => withCacheClear(api.post('/faculty', data)),
  update: (id, data) => withCacheClear(api.put(`/faculty/${id}`, data)),
  delete: (id) => withCacheClear(api.delete(`/faculty/${id}`))
};

export const timetableAPI = {
  generate: (data) => api.post('/generate', data),
  generateConstraintsFromFiles: (files, data = {}) => {
    const formData = new FormData();
    Array.from(files || []).forEach((file) => formData.append('files', file));
    Object.entries(data).forEach(([key, value]) => {
      if (value !== undefined && value !== null) formData.append(key, value);
    });
    return api.post('/constraints/from-files', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  getAll: () => api.get('/timetables'),
  getById: (id) => api.get(`/timetables/${id}`),
  delete: (id) => api.delete(`/timetables/${id}`),
  feasibility: (data) => api.post('/feasibility', data),
  validate: (id) => api.post(`/timetables/${id}/validate`),
  quality: (id) => api.get(`/timetables/${id}/quality`),
  publish: (id) => api.post(`/timetables/${id}/publish`),
  archive: (id) => api.post(`/timetables/${id}/archive`),
  restore: (id) => api.post(`/timetables/${id}/restore`),
  history: (id) => api.get(`/timetables/${id}/history`),
  compare: (id, otherId) => api.get(`/timetables/${id}/compare/${otherId}`),
  policy: () => api.get('/scheduling/policy'),
};

export const combinedGroupAPI = {
  getAll: () => api.get('/combined-groups'),
  create: (data) => api.post('/combined-groups', data),
  update: (id, data) => api.put(`/combined-groups/${id}`, data),
  delete: (id) => api.delete(`/combined-groups/${id}`),
};

export const substitutionAPI = {
  suggest: (data) => api.post('/substitutions/suggest', data),
  list: (date) => api.get('/substitutions', { params: date ? { date } : {} }),
  create: (data) => api.post('/substitutions', data),
  approve: (id) => api.post(`/substitutions/${id}/approve`),
  reject: (id) => api.post(`/substitutions/${id}/reject`),
};

export const analyticsAPI = {
  facultyMatrix: (params = {}) => api.get('/analytics/faculty-matrix', { params }),
  roomUtilisation: (params = {}) => api.get('/analytics/room-utilisation', { params }),
  dataCompleteness: () => api.get('/analytics/data-completeness'),
};

/**
 * Human-readable message from an API error. FastAPI `detail` may be a
 * string, a structured object ({message, feasibility, validation}) or a
 * list of validation errors.
 */
export const errorMessage = (error, fallback = 'Request failed') => {
  const detail = error?.response?.data?.detail;
  if (!detail) return error?.message || fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => d?.msg || JSON.stringify(d)).join('; ');
  }
  if (typeof detail === 'object') return detail.message || fallback;
  return fallback;
};

export const errorDetail = (error) => {
  const detail = error?.response?.data?.detail;
  return detail && typeof detail === 'object' && !Array.isArray(detail) ? detail : null;
};

export const ingestionAPI = {
  upload: (files) => {
    const formData = new FormData();
    Array.from(files).forEach((f) => formData.append('files', f));
    return api.post('/knowledge/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  getProgress: (sessionId) => `${API_BASE_URL}/knowledge/progress/${sessionId}`,
  getReview: (sessionId) => api.get(`/knowledge/review/${sessionId}`),
  applyDecisions: (sessionId, decisions) =>
    api.post('/knowledge/review/apply', { session_id: sessionId, decisions }),
  applyAutoMerges: (sessionId) =>
    api.post(`/knowledge/review/apply-auto/${sessionId}`),
  getHistory: () => api.get('/knowledge/history'),
  getSessionStatus: (sessionId) => api.get(`/knowledge/session/${sessionId}`),
  rollbackSession: (sessionId) =>
    api.post(`/knowledge/history/${sessionId}/rollback`),
  getAuditLogs: (params = {}) => api.get('/knowledge/audit-logs', { params }),
  getAliases: () => api.get('/knowledge/aliases'),
  createAlias: (data) => api.post('/knowledge/aliases', data),
  deleteAlias: (id) => api.delete(`/knowledge/aliases/${id}`),
};

export default api;
