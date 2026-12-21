import { createRoot } from 'react-dom/client'
import App from './App'
import './index.css'

// Not wrapped in <StrictMode>: the run stream opens a WebSocket and the
// backend replays history on every connection, so dev double-mounting would
// open (and discard) a spurious extra stream per run.
createRoot(document.getElementById('root')!).render(<App />)
