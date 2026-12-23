import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.jsx'
import { installStaleChunkReload } from './utils/staleChunk.js'

// Tab mở từ trước lần deploy mới xin chunk đã bị xóa: tải lại một lần để lấy bản mới.
installStaleChunkReload()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
