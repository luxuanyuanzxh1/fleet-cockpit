window.__ModuleLoader__.load({
  id: '@fleet/dsh-cockpit',
  factory: (require) => {
    const React = require('react');
    const h = React.createElement;
    const COCKPIT_ORIGIN = 'http://127.0.0.1:20002';
    const TITLE = '示例工作台';
    const WIDTH_KEY = 'fleet.dshChatWidth';
    let host;
    const frameRef = { current: null };

    const sendTheme = (schemeOverride) => {
      const scheme = schemeOverride || host?.theme?.getTheme?.().active?.colorScheme || (document.body?.hasAttribute('data-ds-dark-theme') ? 'dark' : 'light');
      frameRef.current?.contentWindow?.postMessage({ type: 'fleet:theme', scheme }, COCKPIT_ORIGIN);
    };

    function CockpitShell(props) {
      const [chatOpen, setChatOpen] = React.useState(window.innerWidth > 1000);
      const [historyOpen, setHistoryOpen] = React.useState(false);
      const [chatWidth, setChatWidth] = React.useState(() => {
        try {
          const saved = Number(localStorage.getItem(WIDTH_KEY));
          if (Number.isFinite(saved) && saved > 0) return saved;
        } catch {}
        return 400;
      });
      const [viewportWidth, setViewportWidth] = React.useState(window.innerWidth);
      const [resizing, setResizing] = React.useState(false);
      const [healthText, setHealthText] = React.useState('连接中…');
      const [locksCount, setLocksCount] = React.useState(0);
      const dragRef = React.useRef(null);
      const historyButton = React.useRef(null);
      const selectedPanel = props.usePanelInfo((s) => s.activePanelId);
      const activeSession = props.useSessions((s) =>
        Object.values(s.byId).find((session) => session.retainedBy.mainView > 0)?.id);
      const manager = !!selectedPanel && selectedPanel !== 'conversation';
      const maxWidth = Math.max(1, viewportWidth - (viewportWidth < 640 ? 40 : 200));
      const minWidth = Math.min(300, maxWidth);
      const clampWidth = (width) => Math.round(Math.max(minWidth, Math.min(maxWidth, width)));
      const visibleWidth = clampWidth(chatWidth);

      const closeHistory = () => {
        setHistoryOpen(false);
        historyButton.current?.focus();
      };
      const openHistory = () => {
        if (historyOpen) return closeHistory();
        const sidebar = document.querySelector('[data-slot="sidebar"]');
        if (sidebar?.closest('[data-sidebar-collapsed="true"]')) host.layout.toggleSidebar();
        setHistoryOpen(true);
      };

      React.useEffect(() => {
        setHistoryOpen(false);
      }, [manager]);

      React.useEffect(() => {
        if (!historyOpen) return;
        const sidebar = document.querySelector('[data-slot="sidebar"]');
        if (!sidebar) return;
        const saved = ['id', 'role', 'aria-label', 'tabindex'].map((name) => [name, sidebar.getAttribute(name)]);
        sidebar.id = 'fc-dsh-history';
        sidebar.setAttribute('role', 'region');
        sidebar.setAttribute('aria-label', '历史会话');
        sidebar.tabIndex = -1;
        sidebar.focus();
        const onEscape = (event) => {
          if (event.key === 'Escape' && !event.defaultPrevented) closeHistory();
        };
        document.addEventListener('keydown', onEscape);
        return () => {
          document.removeEventListener('keydown', onEscape);
          saved.forEach(([name, value]) => value === null ? sidebar.removeAttribute(name) : sidebar.setAttribute(name, value));
        };
      }, [historyOpen]);

      const previousSession = React.useRef(activeSession);
      React.useEffect(() => {
        if (previousSession.current === activeSession) return;
        previousSession.current = activeSession;
        if (!historyOpen) return;
        closeHistory();
        setChatOpen(true);
      }, [activeSession, historyOpen]);

      React.useEffect(() => {
        const resize = () => setViewportWidth(window.innerWidth);
        window.addEventListener('resize', resize);
        return () => window.removeEventListener('resize', resize);
      }, []);

      React.useLayoutEffect(() => {
        const html = document.documentElement;
        html.setAttribute('data-fleet-dsh-shell', '1');
        html.setAttribute('data-fleet-dsh-management', manager ? '1' : '0');
        html.setAttribute('data-fleet-dsh-chat-open', chatOpen ? '1' : '0');
        html.toggleAttribute('data-fleet-dsh-history-open', historyOpen && !manager);
        html.toggleAttribute('data-fleet-dsh-resizing', resizing);
        html.style.setProperty('--fc-dsh-chat-width', chatOpen ? `${visibleWidth}px` : '0px');
        return () => {
          html.removeAttribute('data-fleet-dsh-shell');
          html.removeAttribute('data-fleet-dsh-management');
          html.removeAttribute('data-fleet-dsh-chat-open');
          html.removeAttribute('data-fleet-dsh-history-open');
          html.removeAttribute('data-fleet-dsh-resizing');
          html.style.removeProperty('--fc-dsh-chat-width');
        };
      }, [chatOpen, visibleWidth, manager, resizing, historyOpen]);

      React.useEffect(() => {
        let active = true;
        const poll = async () => {
          try {
            const [ov, lk] = await Promise.all([
              fetch(`${COCKPIT_ORIGIN}/api/menubar-summary`, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).catch(() => null),
              fetch(`${COCKPIT_ORIGIN}/api/agent-locks`, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).catch(() => null),
            ]);
            if (!active) return;
            if (ov && ov.ok) {
              const miniState = ov.mini_online ? 'Mini 在线' : 'Mini 离线';
              setHealthText(`健康 ${ov.health_score ?? '--'} 分 · ${miniState}`);
            } else {
              setHealthText('20002 未连接');
            }
            if (lk && lk.ok) setLocksCount(Number(lk.active_count || 0));
          } catch {}
        };
        void poll();
        const id = setInterval(poll, 8000);
        return () => { active = false; clearInterval(id); };
      }, []);

      const saveWidth = (width) => {
        setChatWidth(width);
        try { localStorage.setItem(WIDTH_KEY, String(width)); } catch {}
      };
      const onResizeStart = (e) => {
        if (e.button !== 0 || dragRef.current) return;
        dragRef.current = { pointer: e.pointerId, x: e.clientX, start: visibleWidth, width: visibleWidth };
        e.currentTarget.setPointerCapture(e.pointerId);
        setResizing(true);
      };
      const onResizeMove = (e) => {
        const drag = dragRef.current;
        if (drag?.pointer !== e.pointerId) return;
        drag.width = clampWidth(drag.start + drag.x - e.clientX);
        setChatWidth(drag.width);
      };
      const onResizeEnd = (e) => {
        const drag = dragRef.current;
        if (drag?.pointer !== e.pointerId) return;
        dragRef.current = null;
        setResizing(false);
        saveWidth(drag.width);
      };
      const onResizeKey = (e) => {
        const widths = { ArrowLeft: visibleWidth + 24, ArrowRight: visibleWidth - 24, Home: minWidth, End: maxWidth };
        if (!Object.hasOwn(widths, e.key)) return;
        e.preventDefault();
        saveWidth(clampWidth(widths[e.key]));
      };

      return h('div', { className: 'fc-dsh-root' },
        h('header', { className: 'fc-dsh-top' },
          h('div', { className: 'fc-dsh-left' },
            h('strong', { className: 'fc-dsh-brand' }, TITLE),
            h('span', { className: 'fc-dsh-pill' }, healthText),
            h('span', { className: 'fc-dsh-pill' }, `并发写锁 ${locksCount}`),
          ),
          h('div', { className: 'fc-dsh-actions' },
            manager ? h('button', { onClick: props.closeManager }, '返回中控台') : null,
            !manager && h('button', {
              ref: historyButton, type: 'button', onClick: openHistory,
              'aria-expanded': historyOpen, 'aria-controls': historyOpen ? 'fc-dsh-history' : undefined,
              'aria-label': historyOpen ? '关闭历史会话' : '历史会话',
            }, '历史会话'),
            h('button', { className: 'fc-dsh-standalone', onClick: () => window.open(COCKPIT_ORIGIN, '_blank', 'noopener') }, '独立窗口打开'),
            h('button', { onClick: () => setChatOpen((v) => !v), 'aria-expanded': chatOpen }, chatOpen ? '收起对话' : '打开对话'),
          ),
        ),
        chatOpen && !manager && h('div', { className: 'fc-dsh-edge' },
          h('div', {
            className: 'fc-dsh-resizer',
            role: 'separator',
            tabIndex: 0,
            'aria-label': '调整右侧对话宽度',
            'aria-orientation': 'vertical',
            'aria-valuemin': minWidth,
            'aria-valuemax': maxWidth,
            'aria-valuenow': visibleWidth,
            onKeyDown: onResizeKey,
            onPointerDown: onResizeStart,
            onPointerMove: onResizeMove,
            onPointerUp: onResizeEnd,
            onPointerCancel: onResizeEnd,
            onLostPointerCapture: onResizeEnd,
          })
        )
      );
    }

    function PersistentCockpitWorkbench({ renderFactorySlot, usePanelInfo }) {
      const panel = usePanelInfo((s) => s.activePanelId);
      const manager = !!panel && panel !== 'conversation';
      const [attempt, setAttempt] = React.useState(0);
      const [frameReady, setFrameReady] = React.useState(false);
      const [frameFailed, setFrameFailed] = React.useState(false);

      React.useEffect(() => {
        const receive = (event) => {
          if (event.origin === COCKPIT_ORIGIN && event.source === frameRef.current?.contentWindow &&
              event.data?.type === 'fleet:frame-ready') setFrameReady(true);
        };
        window.addEventListener('message', receive);
        return () => window.removeEventListener('message', receive);
      }, []);

      React.useEffect(() => {
        if (frameReady || frameFailed) return;
        // A failed frame navigation can also fire load in Chromium.
        const timeout = setTimeout(() => {
          if (attempt === 0) setAttempt(1);
          else setFrameFailed(true);
        }, 5000);
        return () => clearTimeout(timeout);
      }, [attempt, frameReady, frameFailed]);

      const reconnect = () => {
        setFrameFailed(false);
        setAttempt((current) => current + 1);
      };

      React.useEffect(() => {
        sendTheme();
        const stopTheme = host.on('theme/change', () => sendTheme());
        return () => stopTheme?.();
      }, []);

      React.useEffect(() => {
        document.documentElement.setAttribute('translate', 'no');
        const retitle = () => { if (document.title !== TITLE) document.title = TITLE; };
        retitle();
        const obs = new MutationObserver(retitle);
        const titleEl = document.querySelector('title');
        if (titleEl) obs.observe(titleEl, { childList: true });
        return () => obs.disconnect();
      }, []);

      return h(React.Fragment, null,
        h('style', null, styles),
        h('section', {
          className: 'fc-dsh-frame-wrap',
          style: {
            position: 'fixed',
            inset: '38px 0 0',
            right: 'var(--fc-dsh-chat-width, 0px)',
            zIndex: 29,
            visibility: manager ? 'hidden' : 'visible',
            pointerEvents: manager ? 'none' : 'auto',
          },
        },
          h('iframe', {
            key: attempt,
            ref: frameRef,
            className: 'fc-dsh-frame',
            'aria-label': '全设备与 AI 集群总控台',
            style: { visibility: frameReady ? 'inherit' : 'hidden' },
            src: `${COCKPIT_ORIGIN}/?harness=1&parent=${encodeURIComponent(location.origin)}`,
            referrerPolicy: 'no-referrer',
            onLoad: (event) => {
              sendTheme();
              event.currentTarget.contentWindow?.postMessage({ type: 'fleet:frame-check' }, COCKPIT_ORIGIN);
            },
          }),
          !frameReady && h('div', { className: 'fc-dsh-frame-status' },
            h('span', { role: 'status' }, frameFailed ? '中控台暂时连不上' : '正在连接中控台…'),
            frameFailed && h('button', { type: 'button', onClick: reconnect }, '重新连接'),
          ),
        ),
        renderFactorySlot('fleet.cockpit-surface', {
          closeManager: () => host.layout.selectPanel(null),
        })
      );
    }

    const styles = `
/* The shell overlay layer sits at z-index 20, below the conversation pane. */
html[data-fleet-dsh-shell="1"] [data-shell-overlay]{z-index:31}
.fc-dsh-root{position:fixed;inset:0;z-index:31;pointer-events:none;font:13px/1.4 var(--dsw-font-family,-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif);color:var(--dsw-alias-label-primary,#f9fafb)}
.fc-dsh-top{pointer-events:auto;position:absolute;inset:0 0 auto;height:38px;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:0 14px 0 max(88px,var(--dsh-frame-leading-clearance,88px));background:var(--dsw-alias-bg-base,#151517);border-bottom:1px solid var(--dsw-alias-border-l2,#ffffff1f);box-sizing:border-box}
.fc-dsh-left,.fc-dsh-actions{display:flex;align-items:center;gap:8px;min-width:0}
.fc-dsh-brand{font-size:13px;font-weight:600;white-space:nowrap}
.fc-dsh-pill{font-size:11.5px;padding:2px 8px;border-radius:999px;border:1px solid var(--dsw-alias-border-l2,#ffffff1f);color:var(--dsw-alias-label-secondary,#cfd3d6);white-space:nowrap}
.fc-dsh-actions button{height:26px;padding:0 10px;border-radius:6px;border:1px solid var(--dsw-alias-border-l2,#ffffff1f);background:transparent;color:var(--dsw-alias-label-secondary,#cfd3d6);font:inherit;cursor:pointer;white-space:nowrap}
.fc-dsh-actions button:hover{background:var(--dsw-alias-interactive-bg-hover,#ffffff14);color:var(--dsw-alias-label-primary,#f9fafb)}
.fc-dsh-frame{border:0;display:block;width:100%;height:100%}
.fc-dsh-frame-status{position:absolute;inset:0;display:grid;place-content:center;justify-items:center;gap:12px;text-align:center;padding:12px;background:var(--dsw-alias-bg-base,#151517);color:var(--dsw-alias-label-primary,#f9fafb);font:13px -apple-system,BlinkMacSystemFont,sans-serif}
.fc-dsh-frame-status button{font:inherit;color:inherit;background:transparent;border:1px solid var(--dsw-alias-border-l2,#777);border-radius:6px;padding:6px 12px;cursor:pointer}
.fc-dsh-edge{position:absolute;top:38px;right:0;bottom:0;width:var(--fc-dsh-chat-width,400px);pointer-events:none}
.fc-dsh-resizer{pointer-events:auto;position:absolute;left:-7px;top:0;bottom:0;width:14px;cursor:col-resize;touch-action:none}
.fc-dsh-resizer::after{content:"";position:absolute;inset:calc(50% - 16px) auto auto 6px;width:2px;height:32px;border-radius:2px;background:var(--dsw-alias-label-caption,#81858c)}
.fc-dsh-resizer:hover,.fc-dsh-resizer:focus-visible,[data-fleet-dsh-resizing] .fc-dsh-resizer{background:var(--dsw-alias-interactive-bg-hover,#ffffff14)}
[data-fleet-dsh-resizing] .fc-dsh-frame{pointer-events:none}
[data-fleet-dsh-resizing] body{cursor:col-resize;user-select:none}
@media(max-width:760px){.fc-dsh-top{padding-left:12px;gap:8px}.fc-dsh-pill,.fc-dsh-actions .fc-dsh-standalone{display:none}.fc-dsh-brand{overflow:hidden;text-overflow:ellipsis}}
html[data-fleet-dsh-shell="1"] .pXSMma_headline,
html[data-fleet-dsh-shell="1"] .pXSMma_root:not(:has(.pXSMma_body>*)),
html[data-fleet-dsh-shell="1"] [data-slot="conversation.hero.agentPreset"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.hero.options"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.input.permission"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.input.left"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.input.right"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.input.activity"],
html[data-fleet-dsh-shell="1"] [data-slot="conversation.input.plan"],
html[data-fleet-dsh-shell="1"] button._1kL45W_button{display:none!important}
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"]:not([data-fleet-dsh-history-open]) [data-slot="sidebar"],
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"] [data-shell-leading]{display:none!important}
html[data-fleet-dsh-history-open] [data-slot="sidebar"]{display:block!important;position:fixed;inset:38px auto 0 0;z-index:32;width:min(340px,100%);background:var(--dsw-alias-bg-base);border-right:1px solid var(--dsw-alias-border-l2);box-shadow:6px 0 18px #0002}
html[data-fleet-dsh-history-open] [data-slot="sidebar"]>div{width:100%!important;padding-top:10px}
html[data-fleet-dsh-history-open] [data-slot="sidebar"]>div>:not(:has([data-slot="sidebar.workspaces"])){display:none}
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"] [data-slot="main.conversation"]>div[data-phase]{position:fixed!important;z-index:30;top:38px;right:0;bottom:0;width:var(--fc-dsh-chat-width,400px);height:calc(100dvh - 38px);min-width:0;border-left:.5px solid var(--dsw-alias-border-l2,#ffffff1f);--dsh-frame-leading-clearance:0px;box-sizing:border-box}
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"][data-fleet-dsh-chat-open="0"] [data-slot="main.conversation"]>div[data-phase]{display:none!important}
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"] [data-slot="main.conversation"] [data-conversation-content]{--dsh-chat-content-width:min(calc(100% - 32px),920px);--dsh-composer-card-max-width:min(calc(100% - 16px),952px);--dsh-composer-side-clearance:8px}
html[data-fleet-dsh-shell="1"][data-fleet-dsh-management="0"] [data-slot="main.conversation"] .wSkVaW_widthHandle{display:none}
`;

    return {
      inject: ['slots', 'layout', 'theme'],
      apply(ctx) {
        host = ctx;
        ctx.effect(() => ctx.slots.registerFactory({ name: 'fleet.cockpit-surface', scope: 'root' }, CockpitShell), 'fleet.surface-factory');
        ctx.effect(() => ctx.slots.inject('shell.overlay', () => ctx.slots.register({ name: 'shell.overlay', id: 'fleet.persistent-cockpit', order: 10 }, PersistentCockpitWorkbench)), 'fleet.persistent-shell');
      },
    };
  },
});
