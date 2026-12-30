import type { Metadata } from 'next';
import './globals.css';
import { SessionProvider } from './session';

export const metadata: Metadata = {
  referrer: 'no-referrer',
  title: 'Claw View — Engineering Drawing Intelligence',
  description: 'Scan engineering drawings and compare drawing revisions with Claw View.',
};

const THEME_INIT_SCRIPT = `(function(){try{var p=new URLSearchParams(window.location.search).get('theme');var t=(p==='dark'||p==='light')?p:window.localStorage.getItem('claw-view.theme.v1');document.documentElement.setAttribute('data-theme',t==='dark'?'dark':'light');}catch(e){document.documentElement.setAttribute('data-theme','light');}})();`;

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-Hant" data-theme="light" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body>
        <SessionProvider>{children}</SessionProvider>
      </body>
    </html>
  );
}
