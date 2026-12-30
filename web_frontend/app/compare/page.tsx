import Link from 'next/link';
import { BrandMark, ThemeSwitch } from '../theme';
import { AdminOpsNavLink, IdentityBadge } from '../session';

export default function ComparePage() {
  return (
    <main className="portal-shell compare-shell">
      <header className="portal-header">
        <Link className="brand" href="/" aria-label="Claw View 首頁">
          <BrandMark size={24} />
          <span>Claw View</span>
        </Link>

        <nav className="portal-nav-pill" aria-label="主導覽">
          <Link className="portal-nav-item" href="/">總覽</Link>
          <Link className="portal-nav-item" href="/scan">智慧掃描</Link>
          <Link className="portal-nav-item is-active" href="/compare" aria-current="page">版本比較</Link>
          <AdminOpsNavLink className="portal-nav-item" />
        </nav>

        <div className="portal-header-right">
          <IdentityBadge />
          <ThemeSwitch />
        </div>
      </header>

      <section className="compare-main">
        <div className="compare-layout">
          <div className="compare-copy">
            <div>
              <p className="portal-micro-label">MODULE 02 · COMING NEXT</p>
              <h1>多版本圖紙差異比對</h1>
              <p className="compare-description">
                跨版本工程圖紙比對功能即將推出。屆時可同時匯入前後版本圖紙，直覺檢視結構異動與公差修訂，讓每一次工程變更審查更加清晰可靠。
              </p>
            </div>

            <div className="portal-flow">
              <p className="portal-micro-label">核心能力預覽</p>
              <ol className="portal-flow-list">
                <li>
                  <span className="portal-flow-index">01</span>
                  <div>
                    <strong>視圖疊合</strong>
                    <span>前後版本圖紙自動對位，秒級呈現幾何結構變化</span>
                  </div>
                </li>
                <li>
                  <span className="portal-flow-index">02</span>
                  <div>
                    <strong>公差追蹤</strong>
                    <span>精準高亮尺寸修訂與新增刪除項目，杜絕漏檢</span>
                  </div>
                </li>
                <li>
                  <span className="portal-flow-index">03</span>
                  <div>
                    <strong>變更交付</strong>
                    <span>一鍵輸出工程變更核對清單，無縫銜接品質審查</span>
                  </div>
                </li>
              </ol>
            </div>

            <div className="compare-actions">
              <Link className="btn-hairline" href="/">← 返回總覽</Link>
              <Link className="btn-solid" href="/scan">前往智慧掃描 →</Link>
            </div>
          </div>

          <div className="hero-plate compare-plate" aria-hidden="true">
            <span className="reg-mark reg-mark-tl" />
            <span className="reg-mark reg-mark-tr" />
            <span className="reg-mark reg-mark-bl" />
            <span className="reg-mark reg-mark-br" />

            <p className="hero-plate-kicker">REVISION DIFF · PREVIEW</p>

            <svg className="compare-plate-svg" viewBox="0 0 560 240" fill="none">
              {/* REV A Sheet */}
              <rect x="8" y="14" width="236" height="212" rx="6" stroke="var(--hero-plate-border)" strokeOpacity="0.65" strokeWidth="1.2" />
              <text x="24" y="38" fontFamily="var(--font-geist-mono)" fontSize="12" fill="var(--text-muted)">REV A · BASELINE</text>
              <line x1="24" y1="50" x2="228" y2="50" stroke="var(--hero-plate-line)" strokeWidth="0.9" />
              <rect x="44" y="76" width="164" height="106" rx="4" stroke="var(--text-muted)" strokeWidth="1.2" strokeOpacity="0.72" />
              <line x1="32" y1="129" x2="220" y2="129" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="8 4 2 4" />
              <line x1="126" y1="64" x2="126" y2="196" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="8 4 2 4" />
              <circle cx="126" cy="129" r="28" stroke="var(--text-muted)" strokeWidth="1.3" strokeOpacity="0.82" />
              <circle cx="62" cy="94" r="5" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.65" />
              <circle cx="190" cy="94" r="5" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.65" />
              <circle cx="62" cy="164" r="5" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.65" />
              <circle cx="190" cy="164" r="5" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.65" />
              <text x="24" y="212" fontFamily="var(--font-geist-mono)" fontSize="11" fill="var(--text-muted)">Ø42.00 ±0.05</text>

              {/* Center Diff Arrow */}
              <line x1="258" y1="120" x2="300" y2="120" stroke="var(--sig-ai)" strokeWidth="1.5" strokeDasharray="4 4" />
              <polygon points="304,120 295,115 295,125" fill="var(--sig-ai)" />

              {/* REV B Sheet */}
              <rect x="316" y="14" width="236" height="212" rx="6" stroke="var(--hero-plate-border)" strokeWidth="1.4" />
              <text x="332" y="38" fontFamily="var(--font-geist-mono)" fontSize="12" fill="var(--sig-ai)">REV B · DIFF HIGHLIGHT</text>
              <line x1="332" y1="50" x2="536" y2="50" stroke="var(--hero-plate-line)" strokeWidth="0.9" />
              <rect x="352" y="76" width="164" height="106" rx="4" stroke="var(--text-secondary)" strokeWidth="1.2" />
              <line x1="340" y1="129" x2="528" y2="129" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="8 4 2 4" />
              <line x1="434" y1="64" x2="434" y2="196" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="8 4 2 4" />
              {/* Modified bore highlighted in amber-orange */}
              <circle cx="434" cy="129" r="30" stroke="var(--sig-sel)" strokeWidth="2" fill="var(--sig-sel)" fillOpacity="0.1" />
              <circle cx="370" cy="94" r="5" stroke="var(--text-secondary)" strokeWidth="1.1" />
              <circle cx="498" cy="94" r="5" stroke="var(--text-secondary)" strokeWidth="1.1" />
              <circle cx="370" cy="164" r="5" stroke="var(--text-secondary)" strokeWidth="1.1" />
              <circle cx="498" cy="164" r="5" stroke="var(--text-secondary)" strokeWidth="1.1" />
              {/* Added feature highlighted in emerald */}
              <rect x="468" y="142" width="34" height="24" rx="3" stroke="var(--sig-ok)" strokeWidth="1.6" fill="var(--sig-ok)" fillOpacity="0.12" />
              <text x="332" y="212" fontFamily="var(--font-geist-mono)" fontSize="11" fill="var(--sig-sel)">Ø42.00 ±0.02 · MODIFIED</text>
            </svg>

            <div className="hero-plate-footer">
              <span>BASELINE · OVERLAY · ECN REPORT</span>
              <span>MODULE 02</span>
            </div>
          </div>
        </div>
      </section>
    </main>
  );
}
