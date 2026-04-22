import React from 'react';
import ReactDOM from 'react-dom/client';
import { Toaster } from 'sonner';
import { PrivyProviderWrapper } from './lib/privy';
import { ThemeSync } from './ThemeContext';
import App from './App';
import LandingPage from './LandingPage';
import InviteGate from './components/InviteGate';
import './globals.css';

const isApp = /^\/app(\/|$)/.test(window.location.pathname);

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isApp ? (
      <InviteGate>
        <PrivyProviderWrapper>
          <ThemeSync />
          <App />
          <Toaster
            theme="dark"
            position="top-right"
            richColors
            closeButton
            duration={6000}
          />
        </PrivyProviderWrapper>
      </InviteGate>
    ) : (
      <LandingPage />
    )}
  </React.StrictMode>
);
