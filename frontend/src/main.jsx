import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import './index.css'
import axios from 'axios'
import { installAxiosInterceptors } from './utils/axiosInterceptors'

axios.defaults.withCredentials = true;
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") ?? "";
axios.defaults.baseURL = API_BASE_URL;

const { fetchCsrfToken } = installAxiosInterceptors(axios, { apiBaseUrl: API_BASE_URL });
fetchCsrfToken();

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
