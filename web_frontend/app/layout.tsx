import type { Metadata } from 'next';
import './globals.css';
import { SessionProvider } from './session';

export const metadata: Metadata = {
  referrer: 'no-referrer',
  title: 'Claw View — Engineering Drawing Intelligence',
  description: 'Scan engineering drawings and compare drawing revisions with Claw View.',
};

const THEME_INIT_SCRIPT = `(function () {
  try {
    var theme = (new URLSearchParams(window.location.search).get('theme') || '').trim().toLowerCase();
    if (theme !== 'light' && theme !== 'dark') {
      theme = window.localStorage.getItem('claw-view.theme.v1');
    }
    if (theme === 'light' || theme === 'dark') {
      document.documentElement.setAttribute('data-theme', theme);
    }
  } catch (e) {
    // Keep the initial HTML theme when storage is unavailable.
  }
})();`;

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-Hant" data-theme="dark" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body>
        <SessionProvider>{children}</SessionProvider>
      </body>
    </html>
  );
}
