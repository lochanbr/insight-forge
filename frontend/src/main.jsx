import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { ClerkProvider } from '@clerk/react'
import './index.css'
import App from './App.jsx'

const clerkPublishableKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY

createRoot(document.getElementById('root')).render(
  <StrictMode>
    {clerkPublishableKey
      ? <ClerkProvider publishableKey={clerkPublishableKey}><App /></ClerkProvider>
      : <main style={{ minHeight: '100vh', display: 'grid', placeContent: 'center', padding: 24, background: '#090d13', color: '#edf2f7', fontFamily: 'sans-serif', textAlign: 'center' }}>
          <h1>Sign-in is not configured</h1>
          <p>Set VITE_CLERK_PUBLISHABLE_KEY to your Clerk publishable key and restart the frontend.</p>
        </main>}
  </StrictMode>,
)
