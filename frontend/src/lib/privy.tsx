import { type ReactNode } from 'react';
import { PrivyProvider } from '@privy-io/react-auth';
import { toSolanaWalletConnectors } from '@privy-io/react-auth/solana';

const appId = import.meta.env.VITE_PRIVY_APP_ID as string | undefined;

export function PrivyProviderWrapper({ children }: { children: ReactNode }) {
  if (!appId) {
    return <>{children}</>;
  }

  return (
    <PrivyProvider
      appId={appId}
      config={{
        // Wallet-only login — no email/social needed for a Solana trading app.
        loginMethods: ['wallet'],
        appearance: {
          theme: 'dark',
          accentColor: '#00e5ff',
          showWalletLoginFirst: true,
          // Only show Solana wallets in the connect modal.
          walletChainType: 'solana-only',
          walletList: [
            'detected_solana_wallets',
            'phantom',
            'solflare',
          ],
        },
        externalWallets: {
          // Required for Solana external wallets to connect correctly.
          solana: {
            connectors: toSolanaWalletConnectors(),
          },
        },
        embeddedWallets: {
          solana: {
            // Create an embedded Solana wallet for users who don't bring their own.
            createOnLogin: 'users-without-wallets',
          },
        },
      }}
    >
      {children}
    </PrivyProvider>
  );
}
