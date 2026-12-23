"""
Floating Action Buttons (FABs) & Support Panel:
1. Scroll-to-Top button (appears on scroll > 160px, smooth scroll to top)
2. Theme Toggle button (Sun for Light Mode / Moon for Dark Mode, synced to Streamlit state & localStorage)
3. Support button (bottom-right, opens Help Center, FAQ, Contact Support & functional Report a Problem tab)

Injects a lightweight singleton controller directly into window.parent.document so event listeners
survive Streamlit iframe reruns and never collide with forms, camera previews, or mobile navigation.
"""
import json
import streamlit as st
import streamlit.components.v1 as components
from frontend.utils.api_client import PUBLIC_API_BASE_URL
from frontend.utils.theme import get_theme, toggle_theme


_PARENT_CONTROLLER_JS = r"""
(function() {
  if (window.__faSyncControls) return;
  const doc = document;
  const win = window;

  const sunSvg = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';
  const moonSvg = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  const upSvg = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>';
  const helpSvg = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';

  const scrollEls = () => Array.from(doc.querySelectorAll('[data-testid="stAppViewContainer"], [data-testid="stMain"], section.main, .stApp'));
  const getScrollTop = (evTarget) => {
    let maxTop = Math.max(win.scrollY || 0, doc.documentElement.scrollTop || 0, doc.body ? doc.body.scrollTop : 0);
    for (const el of scrollEls()) {
      if (el.scrollTop > maxTop) maxTop = el.scrollTop;
    }
    if (evTarget && typeof evTarget.scrollTop === 'number' && evTarget.scrollTop > maxTop) {
      maxTop = evTarget.scrollTop;
    }
    return maxTop;
  };
  const updateScrollBtn = (ev) => {
    const btn = doc.getElementById('fa-fab-scroll');
    if (!btn) return;
    if (getScrollTop(ev && ev.target) > 160) btn.classList.add('visible');
    else btn.classList.remove('visible');
  };

  function ensureDom() {
    let dock = doc.getElementById('fa-fab-dock');
    if (!dock) {
      dock = doc.createElement('div');
      dock.id = 'fa-fab-dock';
      dock.setAttribute('role', 'region');
      dock.setAttribute('aria-label', 'Quick floating actions');
      dock.innerHTML =
        '<button id="fa-fab-scroll" class="fa-fab-btn fa-fab-scroll" type="button" aria-label="Scroll to top" data-tooltip="Back to top">' + upSvg + '</button>' +
        '<button id="fa-fab-theme" class="fa-fab-btn" type="button" aria-label="Toggle Light or Dark mode"></button>' +
        '<button id="fa-fab-support" class="fa-fab-btn fa-fab-btn-primary" type="button" aria-label="Open Help Center and Support" data-tooltip="Help & Support" aria-expanded="false">' + helpSvg + '</button>';
      doc.body.appendChild(dock);

      const panel = doc.createElement('div');
      panel.id = 'fa-support-panel';
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-label', 'Face AI Support Center');
      panel.innerHTML = `
        <div class="fa-sup-header">
          <span style="font-weight:800;font-size:15px;">Face AI Support Center</span>
          <button id="fa-sup-close" type="button" aria-label="Close support panel" style="background:none;border:none;color:inherit;font-size:20px;cursor:pointer;line-height:1;padding:2px 6px;">&times;</button>
        </div>
        <div class="fa-sup-tabs" role="tablist">
          <button class="fa-sup-tab active" data-tab="help" type="button" role="tab">Help</button>
          <button class="fa-sup-tab" data-tab="faq" type="button" role="tab">FAQ</button>
          <button class="fa-sup-tab" data-tab="contact" type="button" role="tab">Contact</button>
          <button class="fa-sup-tab" data-tab="report" type="button" role="tab">Report</button>
        </div>
        <div id="fa-sup-help" class="fa-sup-section active">
          <p style="margin:0 0 8px 0;"><b>Help Center — Quick Guide</b></p>
          <div class="fa-faq-item"><b>1. 3-Step Registration:</b> Enter basic details, complete the automatic 5-pose live face enrollment, and create a strong password.</div>
          <div class="fa-faq-item"><b>2. Company Scanner:</b> Sign in via <b>Login → Company</b> to activate the authorized company scanner on Home.</div>
          <div class="fa-faq-item" style="margin-bottom:0;"><b>3. First &amp; Second Scan:</b> First scan marks Check-In; second scan prompts <b>LEAVE</b> or <b>STAY</b>.</div>
        </div>
        <div id="fa-sup-faq" class="fa-sup-section">
          <div class="fa-faq-item"><b>Why is my camera not opening?</b><br/>Grant camera permission in your browser and ensure the site uses HTTPS (or localhost).</div>
          <div class="fa-faq-item"><b>How does Leave vs Stay work?</b><br/>Choosing <b>LEAVE</b> saves your check-out time and working hours. Choosing <b>STAY</b> keeps your check-in active and asks again on your next scan.</div>
          <div class="fa-faq-item" style="margin-bottom:0;"><b>Are raw photos stored?</b><br/>No. Frames stay in memory during scanning and only encrypted 512-D ArcFace templates are stored.</div>
        </div>
        <div id="fa-sup-contact" class="fa-sup-section">
          <p style="margin:0 0 8px 0;"><b>Contact Support &amp; Routing</b></p>
          <div class="fa-faq-item"><b>Employees &amp; Developers:</b> Open <b>Dashboard → Leave Requests</b> to contact Admin / Company Admin.</div>
          <div class="fa-faq-item"><b>Account &amp; Security:</b> Review alerts, revoke unknown devices, or re-enroll biometrics under <b>Account Settings</b>.</div>
          <div class="fa-faq-item" style="margin-bottom:0;"><b>System Diagnostics:</b> Company Admins can check API, MySQL, and CV health in <b>Company Dashboard → System Diagnostics</b>.</div>
        </div>
        <div id="fa-sup-report" class="fa-sup-section">
          <p style="margin:0 0 8px 0;"><b>Report a Problem</b></p>
          <input id="fa-rep-name" class="fa-sup-input" type="text" placeholder="Your Name *" maxlength="120" aria-label="Your Name" />
          <input id="fa-rep-email" class="fa-sup-input" type="email" placeholder="Email ID (optional)" maxlength="180" aria-label="Your Email" />
          <textarea id="fa-rep-desc" class="fa-sup-input" rows="3" placeholder="Describe the issue (page, browser, error message)..." maxlength="800" aria-label="Problem Description"></textarea>
          <button id="fa-rep-submit" class="fa-sup-submit" type="button">Submit Issue Report</button>
          <div id="fa-rep-status" class="fa-sup-msg" role="status" aria-live="polite"></div>
        </div>
      `;
      doc.body.appendChild(panel);

      win.addEventListener('scroll', updateScrollBtn, { passive: true });
      doc.addEventListener('scroll', updateScrollBtn, { passive: true, capture: true });

      doc.getElementById('fa-fab-scroll').addEventListener('click', () => {
        for (const el of scrollEls()) {
          if (el.scrollTop > 0) el.scrollTo({ top: 0, behavior: 'smooth' });
        }
        win.scrollTo({ top: 0, behavior: 'smooth' });
        if (doc.documentElement.scrollTop > 0) doc.documentElement.scrollTo({ top: 0, behavior: 'smooth' });
      });

      doc.getElementById('fa-fab-theme').addEventListener('click', () => {
        const nextMode = (win.localStorage.getItem('fa_theme') === 'dark') ? 'light' : 'dark';
        try { win.localStorage.setItem('fa_theme', nextMode); } catch (e) {}
        const trigger = Array.from(doc.querySelectorAll('button')).find(b => b.innerText.trim() === 'Toggle color theme');
        if (trigger) trigger.click();
      });

      const supBtn = doc.getElementById('fa-fab-support');
      const supClose = doc.getElementById('fa-sup-close');
      const togglePanel = (force) => {
        const open = typeof force === 'boolean' ? force : !panel.classList.contains('open');
        panel.classList.toggle('open', open);
        supBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      };
      supBtn.addEventListener('click', () => togglePanel());
      supClose.addEventListener('click', () => togglePanel(false));
      doc.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') togglePanel(false); });

      panel.querySelectorAll('.fa-sup-tab').forEach(tabBtn => {
        tabBtn.addEventListener('click', () => {
          const target = tabBtn.getAttribute('data-tab');
          panel.querySelectorAll('.fa-sup-tab').forEach(b => b.classList.toggle('active', b === tabBtn));
          panel.querySelectorAll('.fa-sup-section').forEach(s => s.classList.toggle('active', s.id === 'fa-sup-' + target));
        });
      });

      doc.getElementById('fa-rep-submit').addEventListener('click', async () => {
        const liveCfg = win.__faCfg || {};
        const nameInput = doc.getElementById('fa-rep-name');
        const emailInput = doc.getElementById('fa-rep-email');
        const descInput = doc.getElementById('fa-rep-desc');
        const statusEl = doc.getElementById('fa-rep-status');
        const submitBtn = doc.getElementById('fa-rep-submit');
        const author = (nameInput.value || liveCfg.userName || '').trim();
        const email = (emailInput.value || liveCfg.userEmail || '').trim();
        const text = (descInput.value || '').trim();
        if (!author || text.length < 5) {
          statusEl.style.color = liveCfg.error || '#EF4444';
          statusEl.textContent = 'Please enter your name and at least 5 characters describing the issue.';
          return;
        }
        submitBtn.disabled = true;
        submitBtn.textContent = 'Submitting...';
        statusEl.textContent = '';
        try {
          const hdrs = { 'Content-Type': 'application/json' };
          if (liveCfg.authToken) hdrs['Authorization'] = 'Bearer ' + liveCfg.authToken;
          const resp = await fetch(liveCfg.apiBase + '/public/comments', {
            method: 'POST',
            headers: hdrs,
            body: JSON.stringify({
              author_name: author,
              author_email: email || null,
              rating: 3,
              comment_text: '[Issue Report] ' + text
            })
          });
          const data = await resp.json();
          if (!resp.ok) {
            statusEl.style.color = liveCfg.error || '#EF4444';
            statusEl.textContent = data.detail || 'Could not submit issue report.';
          } else {
            statusEl.style.color = liveCfg.success || '#10B981';
            statusEl.textContent = 'Issue report submitted for administrator review.';
            descInput.value = '';
          }
        } catch (err) {
          statusEl.style.color = liveCfg.error || '#EF4444';
          statusEl.textContent = 'Network error reaching backend API.';
        } finally {
          submitBtn.disabled = false;
          submitBtn.textContent = 'Submit Issue Report';
        }
      });
    }
    scrollEls().forEach(el => {
      if (!el.dataset.faScrollBound) {
        el.dataset.faScrollBound = '1';
        el.addEventListener('scroll', updateScrollBtn, { passive: true });
      }
    });
    updateScrollBtn();
  }

  win.__faSyncControls = function(cfg) {
    win.__faCfg = cfg;
    try {
      const saved = win.localStorage.getItem('fa_theme');
      const url = new URL(win.location.href);
      if (!url.searchParams.get('theme') && (saved === 'dark' || saved === 'light') && saved !== cfg.mode) {
        const trigger = Array.from(doc.querySelectorAll('button')).find(b => b.innerText.trim() === 'Toggle color theme');
        if (trigger) trigger.click();
      }
      win.localStorage.setItem('fa_theme', cfg.mode);
    } catch (e) {}

    let styleEl = doc.getElementById('fa-fab-styles');
    if (!styleEl) {
      styleEl = doc.createElement('style');
      styleEl.id = 'fa-fab-styles';
      doc.head.appendChild(styleEl);
    }
    styleEl.textContent = `
      #fa-fab-dock {
        position: fixed; right: 20px; bottom: 20px; z-index: 99990;
        display: flex; flex-direction: column; align-items: flex-end; gap: 10px;
        font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
        transition: transform 0.2s ease, opacity 0.2s ease;
      }
      #fa-fab-dock.compact { right: 12px; bottom: 12px; gap: 8px; opacity: 0.94; }
      .fa-fab-btn {
        width: 46px; height: 46px; border-radius: 50%;
        border: 1px solid ${cfg.border}; background: ${cfg.bgCard}; color: ${cfg.textPrimary};
        box-shadow: ${cfg.shadowFab}; display: inline-flex; align-items: center; justify-content: center;
        cursor: pointer; position: relative; padding: 0; touch-action: manipulation;
        transition: transform 0.18s ease, background-color 0.2s ease, border-color 0.2s ease, opacity 0.2s ease;
      }
      #fa-fab-dock.compact .fa-fab-btn { width: 40px; height: 40px; }
      .fa-fab-btn-primary { background: ${cfg.primary}; border-color: ${cfg.primary}; color: ${cfg.btnText}; }
      .fa-fab-btn:hover { transform: translateY(-2px); border-color: ${cfg.primary}; }
      .fa-fab-btn:focus-visible { outline: 3px solid ${cfg.primary}; outline-offset: 2px; }
      .fa-fab-scroll { opacity: 0; pointer-events: none; transform: translateY(8px); }
      .fa-fab-scroll.visible { opacity: 1; pointer-events: auto; transform: translateY(0); }
      @media (hover: hover) and (pointer: fine) {
        .fa-fab-btn[data-tooltip]::before {
          content: attr(data-tooltip); position: absolute; right: 56px; top: 50%; transform: translateY(-50%);
          background: #0F172A; color: #F8FAFC; font-size: 12px; font-weight: 600;
          padding: 5px 10px; border-radius: 8px; white-space: nowrap; opacity: 0; pointer-events: none;
          transition: opacity 0.15s ease; box-shadow: 0 4px 12px rgba(0,0,0,0.25);
        }
        .fa-fab-btn[data-tooltip]:hover::before, .fa-fab-btn[data-tooltip]:focus-visible::before { opacity: 1; }
      }
      #fa-support-panel {
        position: fixed; right: 20px; bottom: 78px; width: min(368px, calc(100vw - 28px));
        max-height: min(74vh, 520px); overflow-y: auto; z-index: 99995;
        background: ${cfg.bgCard}; color: ${cfg.textPrimary}; border: 1px solid ${cfg.border};
        border-radius: 18px; box-shadow: ${cfg.shadowFab}; padding: 18px;
        font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
        opacity: 0; visibility: hidden; pointer-events: none; transform: translateY(10px) scale(0.98);
        transition: opacity 0.18s ease, transform 0.18s ease, visibility 0.18s ease;
      }
      #fa-support-panel.open { opacity: 1; visibility: visible; pointer-events: auto; transform: translateY(0) scale(1); }
      .fa-sup-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid ${cfg.border}; }
      .fa-sup-tabs { display: grid; grid-template-columns: repeat(4, 1fr); gap: 5px; margin-bottom: 12px; }
      .fa-sup-tab {
        padding: 6px 4px; border-radius: 8px; border: 1px solid ${cfg.border};
        background: ${cfg.bgSecondary}; color: ${cfg.textSecondary}; font-size: 11.5px; font-weight: 600; cursor: pointer; text-align: center;
      }
      .fa-sup-tab.active { background: ${cfg.primary}; border-color: ${cfg.primary}; color: ${cfg.btnText}; }
      .fa-sup-section { display: none; font-size: 13px; line-height: 1.55; color: ${cfg.textSecondary}; }
      .fa-sup-section.active { display: block; }
      .fa-sup-section b { color: ${cfg.textPrimary}; }
      .fa-faq-item { border: 1px solid ${cfg.border}; border-radius: 10px; padding: 9px 11px; margin-bottom: 8px; background: ${cfg.bgSecondary}; }
      .fa-sup-input {
        width: 100%; box-sizing: border-box; border-radius: 9px; border: 1px solid ${cfg.border};
        background: ${cfg.bgSecondary}; color: ${cfg.textPrimary}; padding: 8px 10px; font-size: 12.5px; font-family: inherit; margin-bottom: 8px;
      }
      .fa-sup-submit {
        width: 100%; padding: 9px 12px; border-radius: 9px; border: none;
        background: ${cfg.primary}; color: ${cfg.btnText}; font-weight: 700; font-size: 12.5px; cursor: pointer;
      }
      .fa-sup-msg { margin-top: 8px; font-size: 12px; font-weight: 600; }
      @media (max-width: 767px) {
        #fa-fab-dock { right: 12px; bottom: 12px; gap: 8px; }
        .fa-fab-btn { width: 42px; height: 42px; }
        #fa-support-panel { right: 12px; bottom: 64px; padding: 14px; }
      }
      @media (prefers-reduced-motion: reduce) {
        .fa-fab-btn, #fa-support-panel, #fa-fab-dock { transition: none !important; }
      }
    `;

    ensureDom();
    const dock = doc.getElementById('fa-fab-dock');
    if (dock) dock.classList.toggle('compact', Boolean(cfg.scannerOpen));
    if (cfg.scannerOpen) {
      const panel = doc.getElementById('fa-support-panel');
      const supBtn = doc.getElementById('fa-fab-support');
      if (panel && panel.classList.contains('open')) {
        panel.classList.remove('open');
        if (supBtn) supBtn.setAttribute('aria-expanded', 'false');
      }
    }
    const themeBtn = doc.getElementById('fa-fab-theme');
    if (themeBtn) {
      themeBtn.innerHTML = cfg.mode === 'dark' ? sunSvg : moonSvg;
      themeBtn.setAttribute('data-tooltip', cfg.mode === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
      themeBtn.setAttribute('aria-label', cfg.mode === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
    }
    const repName = doc.getElementById('fa-rep-name');
    const repEmail = doc.getElementById('fa-rep-email');
    if (repName && !repName.value && cfg.userName) repName.value = cfg.userName;
    if (repEmail && !repEmail.value && cfg.userEmail) repEmail.value = cfg.userEmail;
  };
})();
"""


def render_floating_controls(scanner_open: bool = False) -> None:
    t = get_theme()
    is_dark = t["name"] == "dark"
    user = st.session_state.get("user") or {}
    token = st.session_state.get("token") or ""

    if st.button("Toggle color theme", key="fa_hidden_theme_trigger"):
        toggle_theme()
        st.rerun()

    cfg_json = json.dumps({
        "mode": t["name"],
        "primary": t["primary"],
        "primaryHover": t["primary_hover"],
        "success": t["success"],
        "error": t["error"],
        "bgCard": t["bg_card"],
        "bgSecondary": t["bg_secondary"],
        "bgElevated": t["bg_elevated"],
        "textPrimary": t["text_primary"],
        "textSecondary": t["text_secondary"],
        "border": t["border"],
        "shadowFab": t["shadow_fab"],
        "btnText": "#0B1120" if is_dark else "#FFFFFF",
        "scannerOpen": bool(scanner_open),
        "apiBase": PUBLIC_API_BASE_URL,
        "authToken": token,
        "userName": user.get("full_name") or "",
        "userEmail": user.get("email") or "",
    })
    ctrl_json = json.dumps(_PARENT_CONTROLLER_JS)

    components.html(
        f"""
        <script>
        (function() {{
          const doc = window.parent.document;
          const win = window.parent;
          if (!doc.getElementById('fa-parent-controller')) {{
            const s = doc.createElement('script');
            s.id = 'fa-parent-controller';
            s.textContent = {ctrl_json};
            doc.head.appendChild(s);
          }}
          if (win.__faSyncControls) {{
            win.__faSyncControls({cfg_json});
          }}
        }})();
        </script>
        """,
        height=0,
    )
