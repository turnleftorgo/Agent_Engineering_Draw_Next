import Link from 'next/link';
import { BrandMark, EngineStatusBadge, ThemeSwitch } from './theme';

export default function Home() {
  return (
    <main className="portal-shell">
      <header className="portal-header">
        <Link className="brand" href="/" aria-label="Claw View 首頁">
          <BrandMark size={24} />
          <span>Claw View</span>
        </Link>

        <nav className="portal-nav-pill" aria-label="主導覽">
          <Link className="portal-nav-item is-active" href="/" aria-current="page">總覽</Link>
          <Link className="portal-nav-item" href="/scan">智慧掃描</Link>
          <Link className="portal-nav-item" href="/compare">版本比較</Link>
        </nav>

        <div className="portal-header-right">
          <EngineStatusBadge />
          <ThemeSwitch />
        </div>
      </header>

      <div className="portal-container">
        <section className="portal-hero-grid" aria-labelledby="hero-title">
          <div className="hero-plate">
            <span className="reg-mark reg-mark-tl" aria-hidden="true" />
            <span className="reg-mark reg-mark-tr" aria-hidden="true" />
            <span className="reg-mark reg-mark-bl" aria-hidden="true" />
            <span className="reg-mark reg-mark-br" aria-hidden="true" />

            <svg
              className="hero-plate-schematic"
              viewBox="0 0 220 300"
              fill="none"
              aria-hidden="true"
            >
              <circle cx="152" cy="148" r="88" stroke="var(--hero-plate-line)" strokeWidth="1" />
              <circle cx="152" cy="148" r="48" stroke="var(--hero-plate-line)" strokeWidth="1" strokeDasharray="4 4" />
              <line x1="48" y1="148" x2="220" y2="148" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="10 4 2 4" />
              <line x1="152" y1="24" x2="152" y2="272" stroke="var(--hero-plate-line)" strokeWidth="0.9" strokeDasharray="10 4 2 4" />
              <rect x="108" y="104" width="88" height="88" stroke="var(--hero-plate-accent)" strokeWidth="1" strokeOpacity="0.4" />
              <rect x="105" y="101" width="5" height="5" fill="var(--hero-plate-accent)" fillOpacity="0.54" />
              <rect x="193" y="189" width="5" height="5" fill="var(--hero-plate-accent)" fillOpacity="0.54" />
            </svg>

            <p className="hero-plate-kicker">CLAW VIEW</p>

            <div className="hero-plate-title-wrap">
              <h1 id="hero-title">
                從圖紙到數據，
                <br />
                從檢驗到交付。
              </h1>
            </div>

            <div className="hero-plate-footer" aria-hidden="true">
              <span>INSPECTION · VERIFICATION · DELIVERY</span>
              <span>PRECISION SUITE</span>
            </div>
          </div>

          <div className="portal-intro">
            <div className="portal-intro-copy">
              <p className="portal-micro-label">CLAW VIEW / 智慧檢驗平台</p>
              <p className="portal-intro-text">
                專為精密製造打造的新一代工程圖紙智慧檢驗工作台。匯入圖紙，即刻完成檢驗項自動辨識、結構化建表與圖表雙向校對，讓首件檢驗與品質交付更加精準從容。
              </p>
            </div>

            <div className="portal-flow">
              <p className="portal-micro-label">檢驗流程</p>
              <ol className="portal-flow-list">
                <li>
                  <span className="portal-flow-index">01</span>
                  <div>
                    <strong>智慧解析</strong>
                    <span>匯入圖紙，自動擷取全圖檢驗要素與公差規格</span>
                  </div>
                </li>
                <li>
                  <span className="portal-flow-index">02</span>
                  <div>
                    <strong>聯動復核</strong>
                    <span>圖紙與數據即時對照，直覺校正每一處細節</span>
                  </div>
                </li>
                <li>
                  <span className="portal-flow-index">03</span>
                  <div>
                    <strong>標準交付</strong>
                    <span>一鍵匯出標準化附圖檢驗報表與完整圖檔</span>
                  </div>
                </li>
              </ol>
            </div>
          </div>
        </section>

        <hr className="portal-divider" />

        <nav className="portal-entries" aria-label="Claw View 功能入口">
          <Link className="portal-entry-row" href="/scan">
            <div className="portal-entry-thumb" aria-hidden="true">
              <svg viewBox="0 0 80 80" fill="none">
                <rect x="6" y="10" width="68" height="60" rx="2" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.55" />
                <line x1="38" y1="10" x2="38" y2="70" stroke="var(--text-muted)" strokeWidth="1" strokeOpacity="0.45" />
                <line x1="12" y1="22" x2="32" y2="22" stroke="var(--text-muted)" strokeWidth="1.2" />
                <line x1="12" y1="32" x2="32" y2="32" stroke="var(--sig-sel)" strokeWidth="1.8" />
                <line x1="12" y1="42" x2="32" y2="42" stroke="var(--sig-ai)" strokeWidth="1.8" />
                <line x1="12" y1="52" x2="28" y2="52" stroke="var(--text-muted)" strokeWidth="1.2" strokeOpacity="0.6" />
                <circle cx="56" cy="40" r="10" stroke="var(--text-primary)" strokeWidth="1.2" strokeOpacity="0.72" />
                <rect x="44" y="28" width="24" height="24" stroke="var(--sig-ai)" strokeWidth="1.2" strokeDasharray="3 2" />
              </svg>
            </div>
            <div className="portal-entry-body">
              <div className="portal-entry-head">
                <h2>01 · 智慧掃描與檢驗工作台</h2>
                <span className="portal-entry-arrow" aria-hidden="true">↗</span>
              </div>
              <p>
                全面自動化整理圖紙檢驗規格，支援圖表即時聯動、高清放大審圖與人工精細複核，快速交付高品質檢驗成果。
              </p>
            </div>
          </Link>

          <Link className="portal-entry-row" href="/compare">
            <div className="portal-entry-thumb" aria-hidden="true">
              <svg viewBox="0 0 80 80" fill="none">
                <rect x="8" y="16" width="28" height="48" rx="2" stroke="var(--text-muted)" strokeWidth="1.1" strokeOpacity="0.6" />
                <rect x="44" y="16" width="28" height="48" rx="2" stroke="var(--text-primary)" strokeWidth="1.1" strokeOpacity="0.8" />
                <circle cx="22" cy="40" r="7" stroke="var(--text-muted)" strokeWidth="1.1" />
                <circle cx="58" cy="40" r="7" stroke="var(--sig-sel)" strokeWidth="1.6" />
                <line x1="36" y1="40" x2="44" y2="40" stroke="var(--sig-ai)" strokeWidth="1.2" strokeDasharray="2 2" />
              </svg>
            </div>
            <div className="portal-entry-body">
              <div className="portal-entry-head">
                <h2>02 · 多版本圖紙差異比對</h2>
                <span className="portal-entry-tag">即將推出</span>
              </div>
              <p>
                跨版本工程圖紙智慧疊合對照，精準識別結構變更與公差修訂，協助團隊高效把關每一次工程變更審查。
              </p>
            </div>
          </Link>
        </nav>
      </div>
    </main>
  );
}
