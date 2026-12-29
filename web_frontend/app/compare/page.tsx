import Link from 'next/link';

export default function ComparePage() {
  return (
    <main className="placeholder-page">
      <header className="site-header">
        <Link className="brand" href="/">
          <span className="brand-mark" aria-hidden="true">CV</span><span>Claw View</span>
        </Link>
        <span className="header-meta">REVISION COMPARE</span>
      </header>
      <section className="placeholder-main">
        <div className="placeholder-content">
          <span className="placeholder-number">MODULE 02 · COMING NEXT</span>
          <h1>比較不同版本圖紙</h1>
          <p>版本比較功能即將推出。屆時您可以上傳兩份圖紙，找出差異位置並查看變更內容。</p>
          <Link className="back-link" href="/">← 返回 Claw View</Link>
        </div>
      </section>
    </main>
  );
}
