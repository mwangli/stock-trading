// AI_GENERATE_START----

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './i18n'; // Import i18n configuration
import App from './App.tsx'
import { AppThemeProvider } from './theme/AppThemeProvider.tsx'
import { AuthProvider } from './auth/AuthContext.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AppThemeProvider>
      {import.meta.env.VITE_APP_MODE === 'desktop' ? <App /> : <AuthProvider><App /></AuthProvider>}
    </AppThemeProvider>
  </StrictMode>,
)
// AI_GENERATE_END----
