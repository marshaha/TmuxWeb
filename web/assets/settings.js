/*
 * The settings panel, shared by every page that has a "设置" button.
 *
 * It renders its own markup and styles so a page only needs:
 *     <script src="/assets/settings.js"></script>
 *     <button id="settings-open">设置</button>
 * and TmuxSettings.mount() wires it up.
 *
 * Contents: change the console password, export/import configuration (one section, two tabs), and
 * log out — the sidebar footer no longer carries a 退出 button.
 */
(() => {
  const STYLE = `
  .ts-direct-row{display:flex;align-items:center;gap:8px;margin:6px 0;padding:6px 8px;border:1px solid var(--line);border-radius:9px;background:var(--surface2)}
  .ts-direct-row code{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:11.5px ui-monospace,SFMono-Regular,Menlo,monospace}
  .ts-direct-kind{flex:none;padding:1px 5px;border-radius:5px;background:var(--accent);color:#fff;font-size:10px;letter-spacing:.04em}
  .ts-copy{flex:none;height:24px;padding:0 8px;font-size:11px}
  .ts-dialog{--ts-rail:color-mix(in srgb,var(--surface2) 74%,var(--card));
    --ts-tint:color-mix(in srgb,var(--accent) 15%,var(--card));
    box-sizing:border-box;width:min(calc(100vw - 40px),900px);max-width:none;
    height:min(90dvh,740px);max-height:none;padding:0;overflow:hidden;
    border:1px solid var(--line,#dddcd5);border-radius:22px;background:var(--card);color:var(--ink,#242421);
    box-shadow:0 22px 80px #0003;font:14px/1.5 system-ui,-apple-system,"Segoe UI","PingFang SC",sans-serif}
  /* Keep the native menus aligned regardless of the longest option. */
  #ts-interface-rows .ts-row{display:grid;grid-template-columns:minmax(0,1fr) min(46%,12rem);align-items:center}
  #ts-interface-rows select{width:100%;font-size:13px}
  #ts-page-title{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ts-shell :is(.ts-form,#ts-plugin-view,.ts-menu){min-height:0}
  #ts-plugin-view:has(.ts-manager){padding:0;overflow:hidden}
  .ts-manager,.ts-manager iframe{box-sizing:border-box;width:100%;height:100%;display:block;border:none}
  .ts-manager{position:relative}
  .ts-manager .ts-hint{position:absolute;inset:14px;pointer-events:none}
  .ts-manager iframe{background:var(--card)}
  .ts-card .ts-link{text-align:start;gap:10px;flex-wrap:nowrap;color:var(--ink);font:500 14px/1.5 system-ui}
  .ts-card .ts-link:hover{color:var(--accent)}
  .ts-bot-item{flex:1;min-width:0;display:grid;gap:3px}
  .ts-bot-item strong,.ts-bot-item small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ts-bot-item small{font-size:12px;color:var(--muted);font-weight:400}
  .ts-activity search{display:flex;flex-wrap:wrap;gap:8px}
  .ts-activity search input{flex:1 1 210px;min-height:40px;border:1px solid var(--line);border-radius:10px;color:var(--ink);background:var(--card);font-size:16px;padding:0 10px}
  .ts-activity search select{flex:1 0 145px;height:40px;font-size:14px}
  .ts-activity details{border-top:1px solid var(--line);overflow-wrap:anywhere}
  .ts-activity summary{cursor:pointer;position:relative;list-style:none;padding:14px 0 14px 18px}
  .ts-activity summary::-webkit-details-marker{display:none}
  .ts-activity summary::before{content:"";position:absolute;top:22px;left:2px;width:6px;height:6px;border:solid var(--muted);border-width:0 1.6px 1.6px 0;transform:rotate(-45deg)}
  .ts-activity details[open] summary::before{transform:rotate(45deg)}
  .ba-line{display:flex;flex-wrap:wrap;align-items:center;gap:5px;font-size:12px}
  .ba-line strong{font-size:14px;margin-right:auto;min-width:0}
  .ba-state{border-radius:8px;padding:3px 7px;color:var(--accent);background:var(--ts-tint);font-weight:600}
  .ba-state:is([data-state=succeeded],[data-state=replied],[data-state=claimed]){color:color-mix(in srgb,#16a367 70%,var(--ink));background:color-mix(in srgb,#16a367 12%,var(--card))}
  .ba-warning,.ba-state:is([data-state=failed],[data-state=cancelled]){color:color-mix(in srgb,#e0533b 70%,var(--ink));background:color-mix(in srgb,#e0533b 12%,var(--card))}
  .ba-preview{display:block;margin:5px 0;line-height:1.5}
  .ts-activity small,.ba-body dt,.ba-body ol{color:var(--muted);font-size:12px}
  .ba-body{background:var(--ts-rail);border-radius:12px;padding:12px;margin-bottom:12px;font-size:13px}
  .ba-body ol,.ba-body dl{margin:0;padding:0}
  .ba-body li{margin-left:14px;line-height:1.8}
  .ba-body li::marker{color:var(--accent)}
  .ba-body dt{margin:10px 0 2px;font-weight:600}
  .ba-body dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
  #ts-bot-search{margin:10px 0}
  #ts-bots .ts-plugin[data-bot-main]{border:0;padding:0}
  #ts-bots .ts-relay{border:0}
  #ts-form .ts-bot-page .ts-field input{width:100%}
  @media(max-width:699px){
    #ts-interface-rows .ts-row{grid-template-columns:minmax(0,1fr) min(54%,12rem)}
    .ts-card .ts-link{min-height:48px}
  }
  .ts-dialog::backdrop{background:rgb(20 22 29 / .32)}
  .ts-shell{display:grid;height:100%;grid-template:66px minmax(0,1fr) / clamp(210px,26%,244px) minmax(0,1fr)}
  .ts-heading,.ts-menu{background:var(--ts-rail);border-right:1px solid var(--line)}
  .ts-heading{grid-area:1/1;display:flex;align-items:baseline;gap:8px;padding:18px 16px 0 20px}
  .ts-heading h2{font:700 22px/1.35 system-ui;margin:0}
  #ts-version{font-size:11px;color:var(--muted);overflow-wrap:anywhere}
  .ts-menu,.ts-form,#ts-plugin-view{min-width:0;overflow:auto;overscroll-behavior:contain;scroll-padding:12px}
  .ts-menu{grid-area:2/1;padding:0 11px 16px}
  .ts-menu h3{margin:12px 10px 5px;font:600 12px/1.5 system-ui;color:var(--muted)}
  .ts-menu h3:first-child{margin-top:0}
  .ts-menu button{box-sizing:border-box;width:100%;min-height:40px;display:flex;align-items:center;gap:10px;
    text-align:start;border:0;background:transparent;color:inherit;font:500 14px/1.4 system-ui;
    cursor:pointer;border-radius:10px;padding:7px 10px;overflow-wrap:anywhere}
  .ts-menu svg{flex:none;box-sizing:border-box;width:25px;height:25px;padding:4px;border-radius:7px;
    fill:none;stroke:white;stroke-width:1.95;stroke-linecap:round;stroke-linejoin:round}
  .ts-menu button[aria-current]{background:var(--ts-tint);font-weight:650}
  .ts-menu button[aria-current]::after{content:"";width:6px;height:6px;margin-left:auto;border-radius:100%;background:var(--accent)}
  @media(hover:hover){.ts-menu button:not([aria-current]):hover,#ts-close:hover{background:color-mix(in srgb,currentColor 8%,transparent)}}
  #ts-logout{margin-top:16px;justify-content:center;color:var(--danger,#c33832)}
  .ts-bar{grid-area:1/2;display:flex;gap:12px;align-items:center;padding:0 58px 0 24px;border-bottom:1px solid var(--line)}
  #ts-page-title{font:650 18px/1.3 system-ui;margin:0;outline:none;overflow-wrap:anywhere}
  #ts-close,#ts-back{color:inherit;font:inherit;border:none;cursor:pointer}
  #ts-close{grid-area:1/2;align-self:center;justify-self:end;display:grid;place-items:center;background:var(--surface2);
    width:34px;height:34px;padding:0;margin-right:14px;border-radius:50%;z-index:1}
  #ts-back{color:var(--accent);white-space:nowrap;background:transparent;min-height:44px;padding:0 4px}
  #ts-back span{display:inline-block;width:8px;height:8px;transform:rotate(-45deg);border:solid currentColor;border-width:2px 0 0 2px}
  .ts-form,#ts-plugin-view{grid-area:2/2;padding:20px 24px 28px;background:color-mix(in srgb,var(--surface2) 50%,var(--card));overflow-wrap:anywhere}
  .ts-shell [hidden]{display:none!important}
  .ts-card,.ts-form .ts-plugin{background:var(--card);border:1px solid var(--line);border-radius:15px;padding:16px}
  .ts-card+.ts-card{margin-top:14px}
  .ts-card h4{margin:0;font:600 15px/1.5 system-ui}
  .ts-card .ts-link+h4{margin:18px 0 6px}
  #ts-theme-current{font-size:13px;font-weight:400;color:var(--muted);margin-left:6px}
  .ts-summary{font-size:12px;color:var(--muted);margin-bottom:8px}
  .ts-summary:empty{display:none}
  .ts-card .ts-row{gap:10px;padding-block:12px;flex-wrap:wrap}
  .ts-card .ts-tail,.ts-card select,.ts-card input{min-width:0;max-width:100%;box-sizing:border-box}
  .ts-card .ts-hint{margin-block:6px}
  .ts-card .ts-hint:last-child{margin-bottom:0}
  .ts-card .ts-btn{height:auto;min-height:34px;max-width:100%;padding-block:6px;white-space:normal;overflow-wrap:anywhere}
  .ts-card .ts-select{min-height:32px}
  @media(pointer:coarse){.ts-menu button{min-height:44px}}
  .ts-card .ts-go{margin-right:4px;color:var(--muted)}
  #ts-themes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(144px,100%),1fr));padding-bottom:12px}
  #ts-themes button{height:auto;min-height:42px;padding-block:8px;text-align:start}
  #ts-themes button[aria-pressed=true]{box-shadow:none;background:var(--ts-tint)}
  #ts-themes button[aria-pressed=true]::after{content:"✓";margin-left:auto;color:var(--accent)}
  @media(prefers-reduced-motion:no-preference){
    .ts-panel:not([hidden]),#ts-plugin-view:not([hidden]){animation:ts-enter .15s ease-out}
    @keyframes ts-enter{from{opacity:.55;transform:translateX(5px)}}
  }
  @media(max-width:699px){
    .ts-dialog{width:calc(100vw - 12px);height:min(94dvh,850px);border-radius:20px}
    .ts-shell{grid-template:58px minmax(0,1fr) / minmax(0,1fr)}
    .ts-bar,#ts-close,.ts-heading{grid-area:1/1}
    .ts-heading{padding:14px 60px 0 18px;border:0}
    .ts-bar{padding-left:14px;gap:8px}
    #ts-close{width:40px;height:40px;margin-right:10px}
    .ts-menu,.ts-form,#ts-plugin-view{grid-area:2/1;border:0;padding:12px 12px max(20px,env(safe-area-inset-bottom))}
    .ts-dialog[data-detail] :is(.ts-menu,.ts-heading),.ts-dialog:not([data-detail]) :is(.ts-form,.ts-bar){display:none}
    .ts-menu{padding-top:0}
    #ts-themes{grid-template-columns:repeat(auto-fit,minmax(min(126px,100%),1fr))}
    .ts-menu .ts-links,#ts-logout{border-radius:15px;background:var(--card)}
    .ts-menu button{min-height:48px;font-size:16px;padding:9px 14px;gap:12px}
    .ts-links button+button{border-top:1px solid var(--line);border-radius:0}
    .ts-links button::after{content:"";width:7px;height:7px;margin-left:auto;transform:rotate(45deg);
      border:solid var(--muted);border-width:1.5px 1.5px 0 0}
    .ts-card,.ts-form .ts-plugin{padding:12px}
    .ts-card .ts-select{min-height:38px}
  }
  .ts-row{display:flex;width:100%;align-items:center;justify-content:space-between;padding:10px 0 8px;
    border:0;border-bottom:1px solid var(--line,#dddcd5);background:none;color:inherit;font:600 13px/1.4 inherit;cursor:pointer}
  .ts-row:hover{color:var(--accent,#c96442)}
  /* Disclosure rows share a right-facing chevron. */
  .ts-row.ts-link{text-decoration:none}
  .ts-select{height:26px;padding:0 6px;border:1px solid var(--line,#dddcd5);border-radius:8px;
    background:var(--card,#fff);color:var(--ink,#242421);font:12px inherit}
  .ts-select:focus-visible{outline:2px solid var(--accent,#c96442);outline-offset:2px}
  .ts-row.ts-static{cursor:default}
  .ts-row.ts-static:hover{color:var(--ink,#242421)}
  .ts-row.ts-static + .ts-hint{margin:0 0 4px;padding-bottom:6px}
  .ts-go{flex:none;width:7px;height:7px;border-top:1.6px solid currentColor;border-right:1.6px solid currentColor;
    transform:rotate(45deg)}
  /* the panel focus goes to the dialog itself, so nothing is ringed when it opens; keyboard users still
     get a brand-coloured ring instead of the browser's blue one */
  .ts-dialog{outline:none}
  .ts-dialog:focus{outline:none}
  .ts-dialog button:focus-visible,.ts-dialog a:focus-visible{outline:2px solid var(--accent,#c96442);outline-offset:2px;border-radius:6px}
  .ts-panel[hidden]{display:none}
  .ts-hint{margin:0 0 10px;color:var(--muted,#73716b);font-size:12px;line-height:1.6}
  .ts-field{display:flex;flex-direction:column;gap:5px;margin-bottom:10px;font-size:12px;color:var(--muted,#73716b)}
  .ts-field input{height:36px;padding:0 10px;border:1px solid var(--line,#dddcd5);border-radius:9px;background:var(--card);
    color:inherit;font:13px inherit;outline:none}
  .ts-field input:focus{border-color:var(--accent,#c96442)}
  .ts-field textarea{width:100%;max-width:100%;min-width:0;box-sizing:border-box;resize:vertical;
    padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);
    font:13px/1.5 ui-monospace,monospace}
  .ts-field textarea:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
  @media(max-width:600px){.ts-field textarea{font-size:16px}}
  .ts-state{margin:6px 0 0;min-height:16px;color:var(--muted,#73716b);font-size:12px}
  .ts-state.good{color:var(--green,#4f9a65)}
  .ts-state.bad{color:var(--danger,#b34b43)}
  .ts-tabs{display:inline-flex;gap:2px;padding:2px;margin-bottom:10px;border:1px solid var(--line,#dddcd5);
    border-radius:9px;background:var(--surface2)}
  .ts-tabs button{height:auto;min-height:34px;padding:0 12px;border:0;border-radius:7px;background:transparent;
    color:var(--muted,#73716b);font:12px inherit;cursor:pointer}
  .ts-tabs button.on{background:var(--card);color:var(--accent,var(--ink));box-shadow:0 1px 3px #0002;font-weight:600}
  .ts-btns{display:flex;flex-wrap:wrap;gap:8px;margin-top:2px}
  .ts-btn{height:auto;min-height:36px;max-width:100%;white-space:normal;overflow-wrap:anywhere;padding:6px 12px;border:1px solid var(--line,#dddcd5);border-radius:9px;background:var(--card);
    color:var(--ink);font:500 13px/1.4 system-ui;cursor:pointer}
  .ts-btn:disabled{opacity:.52;cursor:not-allowed}
  .ts-btn:enabled:hover{border-color:#c8c5bc;background:var(--surface2)}
  .ts-btn.primary{border-color:transparent;background:color-mix(in srgb,var(--accent,#594698) 84%,#171030);color:#fff}
  :is([data-theme=night],[data-theme=claude-code]) .ts-btn.primary{background:var(--accent);color:var(--bg)}
  .ts-btn.primary:enabled:hover{filter:brightness(.94)}
  .ts-btn.danger{color:var(--danger,#b34b43);border-color:#eed6cf}
  .ts-btn.danger:hover{background:color-mix(in srgb,var(--danger) 12%,var(--card))}
  .ts-file{display:flex;align-items:center;min-width:0;gap:10px;margin:0 0 10px}
  .ts-file .ts-btn{display:inline-flex;justify-content:center;align-items:center;gap:6px;flex:none}
  .ts-file .ts-file-name{min-width:0;flex:1}
  .ts-file-name{color:var(--muted,#73716b);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ts-file-name.picked{color:inherit}
  /* 子节点：共享出去的 auth key / 已接入的节点 */
  .ts-keys{display:flex;flex-direction:column;gap:8px;padding:6px 0 2px}
  .ts-key{display:flex;align-items:center;gap:10px;padding:9px 11px;border:1px solid var(--line,#dddcd5);
    border-radius:10px;background:var(--surface2);flex:none}
  .ts-key-main{flex:1;min-width:0}
  .ts-key-name{font-weight:650;font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ts-key-meta{margin-top:2px;color:var(--muted,#73716b);font-size:11.5px;line-height:1.5;overflow-wrap:anywhere}
  .ts-key-value{margin:6px 0 0;padding:7px 9px;border:1px dashed var(--line,#dddcd5);border-radius:9px;
    background:var(--card);color:inherit;font:11.5px ui-monospace,SFMono-Regular,Menlo,monospace;
    overflow-wrap:anywhere;word-break:break-all;user-select:all}
  .ts-key{flex-wrap:wrap}
  .ts-key-actions{display:flex;flex-wrap:wrap;gap:6px;justify-content:flex-end;margin-left:auto}
  .ts-key .ts-btn{flex:none}
  .ts-key form{width:100%}
  .ts-field select{height:36px;padding:0 8px;border:1px solid var(--line,#dddcd5);border-radius:9px;
    background:var(--card);color:inherit;font:13px inherit;outline:none}
  .ts-field select:focus{border-color:var(--accent,#c96442)}
  .ts-field select:disabled{opacity:.55}
  .ts-ext{min-width:0;overflow-wrap:anywhere;color:var(--ink)}
  .ts-ext-body{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
  .ts-ext-tools{display:flex;flex-wrap:wrap;gap:5px}
  .ts-ext-tools .ts-btn{flex:1 0 auto;padding-inline:9px}
  .ts-ext-tools .ts-btn[aria-pressed=true]{color:var(--accent);background:var(--ts-tint);border-color:var(--accent)}
  .ts-ext-search{flex:1 1 100%;min-width:0;box-sizing:border-box;width:100%;padding:10px 12px;margin-top:6px;
    border-radius:12px;background:var(--card);border:1px solid var(--line);font-size:16px;color:var(--ink)}
  .ts-ext-head{display:flex;align-items:center;gap:12px}
  .ts-ext-tile{width:44px;height:44px;flex:none;display:grid;place-items:center;background:var(--ts-tint);
    color:var(--accent);border-radius:13px;font-size:19px;font-weight:600;border:1px solid var(--line)}
  .ts-ext .ts-btns{margin-top:12px}
  .ts-ext .ts-btn{white-space:normal;min-height:38px;overflow-wrap:anywhere}
  .ts-ext .ts-hint{white-space:normal;overflow-wrap:anywhere}
  .ts-ext-preview{display:grid;gap:8px;border-radius:14px;padding:16px;margin-block:12px}
  .ts-ext-preview>div{justify-self:end;padding:9px 12px;border-radius:12px}
  .ts-ext[aria-busy=true] .ts-btn{opacity:.6}
  /* Featured entry into the extension center: full-width, accent-tinted, still a plain button. */
  .ts-ext-featured{display:flex;align-items:center;gap:12px;width:100%;box-sizing:border-box;text-align:start;
    padding:14px;margin-bottom:12px;border-radius:15px;
    border-color:color-mix(in srgb,var(--accent) 45%,var(--line));
    background:linear-gradient(135deg,var(--ts-tint),var(--card) 72%)}
  .ts-ext-featured:enabled:hover{border-color:var(--accent);
    background:linear-gradient(135deg,color-mix(in srgb,var(--accent) 22%,var(--card)),var(--card) 72%)}
  .ts-ext-featured-icon{width:44px;height:44px;flex:none;display:grid;place-items:center;border-radius:13px;
    background:var(--ink);color:var(--card);font-size:17px;font-weight:650}
  @supports (color:contrast-color(red)){
    .ts-ext-featured-icon{background:var(--accent);color:var(--on-accent,contrast-color(var(--accent)))}
  }
  .ts-ext-featured:focus-visible,.ts-ext-cats button:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
  .ts-ext-featured-main{flex:1;min-width:0;display:grid;gap:2px}
  .ts-ext-featured-main strong{font-size:15px}
  .ts-ext-featured-sub{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
  .ts-ext-featured .ts-go{color:var(--muted);width:9px;height:9px}
  /* Category chips under the tabs; pressed state reuses the tab rule above. */
  .ts-ext-cats{display:flex;flex-wrap:wrap;gap:5px;flex:1 1 100%}
  .ts-ext-cats .ts-btn{flex:0 1 auto;min-height:34px;padding-inline:12px;border-radius:999px}
  .ts-ext-group{margin:6px 2px 0;font:600 13px/1.4 system-ui;color:var(--muted)}
  .ts-ext-group:first-child{margin-top:0}
  /* Palette strip: validated color tokens as plain inline backgrounds, no theme CSS loaded. */
  .ts-ext-palette{display:flex;height:10px;margin-top:10px;border:1px solid var(--line);
    border-radius:6px;overflow:hidden}
  .ts-ext-palette>span{flex:1;min-width:0}
  .ts-ext-featured .ts-ext-palette{width:min(168px,100%);height:12px;margin-top:8px;gap:4px;
    border:0;overflow:visible}
  .ts-ext-featured .ts-ext-palette>span{border:1px solid var(--line);border-radius:4px}
  #ts-themes .ts-theme{min-width:0;white-space:normal;overflow-wrap:anywhere}
  #ts-themes .ts-theme span:last-child{min-width:0}
  /* plugin manager */
  .ts-plugins{display:flex;flex-direction:column;gap:8px;padding:10px 0 4px}
  .ts-tail{display:flex;align-items:center;gap:8px}
  .ts-tail .ts-hint{margin:0}
  .ts-themes{display:flex;flex-wrap:wrap;gap:8px;padding:10px 0 6px}
  .ts-theme{display:flex;align-items:center;gap:8px;height:34px;padding:0 11px;border:1px solid var(--line,#dddcd5);
    border-radius:10px;background:var(--card);color:var(--ink,#242421);font:12px inherit;cursor:pointer}
  .ts-theme:hover{border-color:var(--line-strong)}
  .ts-theme[aria-pressed="true"]{border-color:var(--accent,#c96442);box-shadow:0 0 0 2px rgba(201,100,66,.18)}
  .ts-swatch{width:16px;height:16px;border-radius:50%;flex:none}
  .ts-plugin{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--line,#dddcd5);
    border-radius:12px;background:var(--surface2)}
  .ts-plugin-config{display:grid;place-items:center;border:0;border-radius:10px;background:transparent;color:var(--muted);width:36px;min-height:36px;flex:none;padding:0;margin:-6px 0}
  .ts-plugin-config:hover,.ts-plugin-config:focus-visible{background:var(--surface2);color:var(--ink)}
  .ts-plugin-config:disabled{opacity:.4}
  .tr-options textarea{box-sizing:border-box;width:100%;min-width:0;resize:vertical;min-height:88px;font:inherit;font-size:16px;padding:8px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink)}
  .tr-options details{min-width:0}
  .tr-options details label{margin:10px 0}
  .tr-options summary{cursor:pointer;font-weight:600;padding:6px 0}
  .tr-options .tr-review{margin-left:20px;color:var(--muted)}
  .tr-options .tr-review:has(:disabled){opacity:.65}
  .tr-options{display:grid;grid-template-columns:minmax(0,1fr);gap:10px;min-width:0;margin:0;border:0;padding:10px 0 0;border-top:1px solid var(--line);font-size:13px}
  .tr-options legend{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
  .tr-options label,.tr-options [data-custom]:not([hidden]){display:grid;grid-template-columns:minmax(0,1fr);gap:5px;min-width:0;white-space:normal;line-height:1.55}
  .tr-options [data-engine-model]:not([hidden]),.tr-options [data-engine-harness]:not([hidden]){display:grid;grid-template-columns:minmax(0,1fr);gap:10px;min-width:0}
  .tr-options [name=harness-choices] option,.tr-options [data-harness-current]{white-space:normal;overflow-wrap:anywhere}
  .tr-options [name=harness-choices] option{padding:6px 3px}
  .tr-options input[type=checkbox]{flex:none}
  .tr-options [data-model-full]{overflow-wrap:anywhere;color:var(--muted);font-size:13px}
  .tr-options label:has(input[type=checkbox]){display:flex;align-items:center;min-height:30px}
  .tr-options input:not([type=checkbox]),.tr-options .ts-select{box-sizing:border-box;min-width:0;width:100%;height:auto;min-height:2.8em;line-height:1.5;padding:5px 8px;border:1px solid var(--line);border-radius:8px;color:var(--ink);background:var(--card);font-size:14px}
  .tr-pick{display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap}
  .tr-pick select{flex:1 1 200px}
  .tr-options .ts-btn{min-height:36px;height:auto;white-space:normal;padding-block:6px}
  @media(pointer:coarse){
    .tr-options :is(.ts-btn,.ts-select,label:has(input[type=checkbox])){min-height:44px}
  }
  .tr-options [data-engine-free]{display:grid;gap:10px;min-width:0}
  .tr-options .tr-probe{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;color:var(--muted)}
  .tr-probe [data-probe-state]{display:flex;align-items:center;gap:7px;overflow-wrap:anywhere;min-width:0}
  .tr-probe [data-probe-state]::before{content:"";width:8px;height:8px;border-radius:50%;background:currentColor;flex:none}
  .tr-probe [data-result=ok]::before{background:#239965}
  .tr-probe [data-result=bad]::before{background:var(--danger,#bc4141)}
  .tr-options [hidden]{display:none}
  @media (max-width:600px){.tr-options input:not([type=checkbox]),.tr-options .ts-select{font-size:16px}}
  .ts-plugin.off{background:var(--surface2)}
  .ts-plugin-main{flex:1;min-width:0}
  .ts-plugin[data-bot-main]{flex-wrap:wrap}
  .ts-plugin[data-bot-main] .ts-plugin-main{flex:1 1 100%}
  .ts-bot-credentials{flex:1 1 100%;min-width:0;display:flex;align-items:center;flex-wrap:wrap;gap:6px}
  .ts-bot-credentials .ts-hint{margin:0;flex:1 1 175px;overflow-wrap:anywhere}
  #ts-bot-access-box{border:1px solid var(--line);border-radius:12px;background:var(--surface2);padding:12px;scroll-margin-block:20px;overflow-wrap:anywhere}
  #ts-bot-guide .ts-btns{align-items:center;justify-content:space-between}
  #ts-bot-guide .ts-state{margin:0}
  #ts-bot-access{height:clamp(12rem,43dvh,26rem);font:14px/1.65 system-ui}
  #ts-bot-access-box textarea,#ts-bot-guide textarea{display:block;box-sizing:border-box;width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:9px;background:var(--card);color:var(--ink);resize:vertical;overflow-wrap:anywhere}
  #ts-bot-access-box textarea{font:12px/1.5 ui-monospace,monospace}
  #ts-bot-access-box .ts-btn,.ts-bot-credentials .ts-btn{min-height:34px;height:auto;padding:6px 10px;white-space:normal}
  #ts-bot-access-box .ts-btns{margin-block:8px}
  .ts-notice{flex:1 1 100%;min-width:0}
  .ts-notice .ts-notice-toggle{min-height:44px;gap:12px;font:500 14px/1.4 system-ui;
    color:var(--ink);cursor:pointer;text-align:start;flex-wrap:nowrap;padding-block:7px}
  .ts-notice-toggle .ts-switch{margin:0;pointer-events:none}
  .ts-notice-toggle[aria-checked="true"] .ts-switch{background:#4f9a65;border-color:#4f9a65}
  .ts-notice-toggle[aria-checked="true"] .ts-switch::after{transform:translateX(18px)}
  .ts-notice-fields{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:4px 0 10px}
  .ts-notice-fields .ts-hint{flex:1 1 100%;overflow-wrap:anywhere}
  .ts-notice-fields input.ts-bot-mail{box-sizing:border-box;min-height:36px;font-size:14px}
  @media(max-width:600px){.ts-notice-fields input.ts-bot-mail{min-height:40px;font-size:16px}}
  .ts-bot-mail{flex:1 1 170px;min-width:0;height:30px;padding:0 10px;border:1px solid var(--line,#dddcd5);border-radius:9px;
    background:var(--card);color:var(--ink);font:inherit;font-size:12.5px;outline:none}
  .ts-slack{min-width:0;overflow-wrap:anywhere}
  .ts-slack :is(input,select){min-width:0;box-sizing:border-box}
  .ts-slack details{border-bottom:1px solid var(--line);padding:4px 0}
  .ts-slack details[open]{padding-bottom:12px}
  .ts-slack summary{min-height:42px;padding:11px 0;box-sizing:border-box;cursor:pointer;font-size:14px;font-weight:600}
  .ts-slack .ts-select{min-height:38px;width:100%}
  .ts-slack .ts-btn{display:inline-flex;justify-content:center;align-items:center;text-decoration:none;max-width:100%;
    height:auto;min-height:38px;padding:8px 12px;box-sizing:border-box;white-space:normal;line-height:1.35}
  .ts-slack [hidden]{display:none}
  .ts-slack .ts-btns{margin:8px 0}
  .ts-slack .ts-state{margin-bottom:8px}
  .ts-slack-checks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr));gap:6px}
  .ts-slack-checks span{background:var(--surface);padding:8px 10px;border-radius:10px;font-size:12px;color:var(--muted)}
  .ts-slack-checks b{display:block;color:var(--ink);margin-top:3px}
  .ts-slack-checks b.ok{color:var(--green)}
  .ts-slack .ts-field input:user-invalid{border-color:var(--danger)}
  @media(pointer:coarse){.ts-slack .ts-btn,.ts-slack summary,.ts-slack select{min-height:44px}}
  .ts-relay{flex:1 1 100%;min-width:0;font-size:12px;border-top:1px solid var(--line);padding-top:8px;overflow-wrap:anywhere}
  .ts-relay fieldset{border:0;min-inline-size:0;padding:6px 0;margin:0}
  .ts-relay legend{padding:0;font-weight:600}
  .ts-relay .ts-choice{display:inline-flex;align-items:center;gap:5px;min-height:36px;margin-right:10px}
  .ts-relay .ts-choice input{width:16px;height:16px;margin:0;accent-color:var(--accent)}
  .ts-relay .ts-field{margin-top:8px}
  .ts-relay .ts-route{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-block:6px}
  .ts-relay input[type=search]{min-width:0;width:100%;color:var(--ink)}
  .ts-targets{max-height:min(216px,32vh);overflow:auto;border-radius:10px;background:var(--card);border:1px solid var(--line)}
  .ts-targets label:not([hidden]){display:flex;align-items:center;gap:8px;padding:6px 10px;min-height:44px;box-sizing:border-box;cursor:pointer}
  .ts-targets label:has(:checked){background:color-mix(in srgb,var(--accent) 12%,transparent)}
  .ts-targets input{flex:none;width:16px;height:16px;margin:0;accent-color:var(--accent)}
  .ts-targets span{display:grid;min-width:0;gap:2px}
  .ts-targets b,.ts-targets small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ts-targets em{flex:none;margin-left:auto;font-style:normal;color:var(--muted);font-size:11px}
  .ts-targets small{color:var(--muted);font-size:11px}
  .ts-targets p{padding:10px;margin:0}
  .ts-pick-actions{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;margin-top:6px}
  .ts-pick-actions [data-route-more]{border-style:dashed}
  .ts-picked{display:flex;gap:6px;flex-wrap:wrap;max-height:132px;overflow:auto}
  .ts-picked:not(:empty){margin-top:6px;padding:3px}
  .ts-picked button{display:flex;align-items:center;gap:8px;white-space:nowrap;font:inherit;color:var(--ink);
    border:1px solid var(--line);border-radius:12px;background:var(--card);min-height:38px;cursor:pointer;padding:0 10px}
  .ts-picked button span{color:var(--muted)}
  .ts-route span{flex:1 1 120px;min-width:0}
  .ts-plugin[data-bot-main] .ts-btn{flex:none;white-space:nowrap;max-width:100%}
  .ts-bot-title,.ts-bot-alias{display:flex;align-items:center;gap:3px;min-width:0}
  .ts-bot-title .ts-plugin-name{min-width:0;overflow-wrap:anywhere}
  .ts-bot-title .ts-plugin-ver{margin:0;flex:none}
  .ts-bot-title .ts-bot-id{min-width:0;overflow-wrap:anywhere;color:var(--muted);font-size:12px}
  .ts-bot-action{display:inline-grid;place-items:center;flex:none;box-sizing:border-box;cursor:pointer;
    width:32px;height:32px;padding:0;border:none;border-radius:9px;background:transparent;color:var(--muted)}
  .ts-bot-action svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;
    stroke-linecap:round;stroke-linejoin:round}
  .ts-bot-action:enabled:is(:hover,:focus-visible){background:var(--surface2);color:var(--accent)}
  .ts-bot-action:disabled{opacity:.42;cursor:default}
  #ts-bot-rename{color:var(--accent)}
  #ts-bot-alias{box-sizing:border-box;min-width:0;width:100%;height:32px;font-size:14px}
  @media (pointer:coarse),(max-width:600px){
    .ts-bot-action{width:44px;height:44px}
    #ts-bot-alias{height:40px;font-size:16px}
  }
  .ts-bot-mail:focus{border-color:var(--accent,#c96442)}
  .ts-bot-mail.bad{border-color:var(--bad,#b3261e)}
  .ts-plugin-name{font-weight:650;font-size:13px}
  .ts-plugin-ver{margin-left:6px;color:var(--faint,#a09d95);font:10.5px ui-monospace,SFMono-Regular,Menlo,monospace}
  .ts-plugin .ts-hint{margin:3px 0 0;font-size:11.5px}
  .ts-plugin .ts-state{margin:3px 0 0;min-height:0;font-size:11.5px}
  .ts-switch{flex:none;position:relative;width:42px;height:24px;margin-top:2px;padding:0;border:1px solid var(--line,#dddcd5);
    border-radius:999px;background:color-mix(in srgb,var(--ink) 28%,var(--card));cursor:pointer;transition:background .15s,border-color .15s}
  .ts-switch::after{content:'';position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;
    background:var(--switch-thumb,#fff);box-shadow:0 1px 3px #0003;transition:transform .15s}
  .ts-switch[aria-checked="true"]{background:#4f9a65;border-color:#4f9a65}
  .ts-switch[aria-checked="true"]::after{transform:translateX(18px)}
  .ts-switch:disabled{opacity:.5;cursor:default}
  /* fingers need bigger targets than a mouse pointer */
  @media (pointer:coarse){
    .ts-row{padding:13px 0 11px}
    .ts-tabs button{min-height:44px}
    .ts-dialog .ts-btn{min-height:44px}
    .ts-field input,.ts-field select{height:42px;font-size:16px}
    .ts-key{padding:11px 12px}
    .ts-file{gap:7px}
  }
  #harness-panel summary{display:none}
  #harness-preview[data-state]{--job-color:var(--accent);border-inline-start:3px solid var(--job-color);padding:5px 8px;background:var(--surface2);border-radius:5px}
  #harness-preview[data-state="done"]{--job-color:var(--green)}
  #harness-preview[data-state="failed"]{--job-color:var(--danger)}
  #harness-preview[data-state] #harness-job{color:var(--job-color);font-weight:600}
  #harness-elapsed{color:var(--muted);font-size:12px}
  .harness-row{display:flex;align-items:center;flex-wrap:wrap;gap:6px 9px;padding-block:6px;min-width:0}
  .harness-row select{max-width:100%;min-width:0;width:auto;box-sizing:border-box;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:7px;padding:5px}
  #harness-panel [hidden]{display:none}
  .harness-row button{flex:none;white-space:nowrap}
  #harness-panel pre{box-sizing:border-box;max-width:100%;max-height:8em;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;padding:6px 8px;margin:4px 0;background:var(--card);border:1px solid var(--line);border-radius:6px;font-size:12px}
  #harness-progress{max-width:100%;height:.6em}
  #harness-status,#harness-job,#harness-batch{overflow-wrap:anywhere;color:var(--muted);font-size:13px}

  #harness-rows .harness-row{border-top:1px solid var(--line);padding-block:10px}
  .harness-versions{flex:1 1 65%;min-width:0;color:var(--muted);font-size:12px;overflow-wrap:anywhere}
  `;

  const MARKUP = `
  <div class="ts-shell">
    <div class="ts-heading"><h2 id="ts-title">设置</h2><small id="ts-version"></small></div>
    <nav class="ts-menu" id="ts-menu" aria-label="设置分类">
      <h3>通用</h3>
      <div class="ts-links">
        <button type="button" id="ts-theme-toggle" aria-controls="ts-theme-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#8258da"><path d="M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1-3.7c-2-1.4-1-4.3 1-4.3h3c5 0 3-10-6-10ZM7 11h.2M10 7.5h.2M15 8h.2"/></svg>
          外观与侧栏
        </button>
        <button type="button" id="ts-session-toggle" aria-controls="ts-session-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#259e67"><path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-6 3v-3a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 9h8M8 13h5"/></svg>
          会话与分享
        </button>
      </div>
      <h3>主机与连接</h3>
      <div class="ts-links">
        <button type="button" id="ts-direct-toggle" aria-controls="ts-direct-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#317be0"><path d="M5 4h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM12 17v3m-5 0h10"/></svg>
          主机管理
        </button>
        <button type="button" id="ts-harness-toggle" aria-controls="ts-harness-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#475266"><path d="M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm3 5 3 3-3 3m6 0h4"/></svg>
          Harness 管理
        </button>
        <button type="button" id="ts-child-toggle" aria-controls="ts-child-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#128d9c"><path d="M9 3h6v6H9zM3 15h6v6H3zM15 15h6v6h-6zM12 9v3m-6 3v-3h12v3"/></svg>
          子节点接入
        </button>
        <button type="button" id="ts-tunnel-toggle" aria-controls="ts-tunnel-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#248cca"><path d="M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM3 12h18M12 3q-7 9 0 18 7-9 0-18Z"/></svg>
          公网地址
        </button>
      </div>
      <h3>插件与 Bot</h3>
      <div class="ts-links">
        <button type="button" id="ts-plugin-toggle" aria-controls="ts-plugin-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#d47c1c"><path d="M8 7V3m8 4V3M5 8h14v3a7 7 0 0 1-14 0ZM12 18v3"/></svg>
          插件
        </button>
        <button type="button" id="ts-bots-toggle" aria-controls="ts-bots-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#605ad8"><path d="M12 3v4M6 7h12a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-7a3 3 0 0 1 3-3ZM8 12v2m8-2v2"/></svg>
          外部机器人
        </button>
        <button type="button" id="ts-mail-toggle" aria-controls="ts-mail-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#2785df"><path d="M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM4 7l8 6 8-6"/></svg>
          邮件通知
        </button>
      </div>
      <h3>系统</h3>
      <div class="ts-links">
        <button type="button" id="ts-pw-toggle" aria-controls="ts-pw-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#65768d"><path d="M7 10V8a5 5 0 1 1 10 0v2M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2Zm6 4v3"/></svg>
          修改密码
        </button>
        <button type="button" id="ts-io-toggle" aria-controls="ts-io-panel">
          <svg aria-hidden="true" viewBox="0 0 24 24" style="background:#29956f"><path d="M7 3v13m-4-4 4 4 4-4m6 9V8m-4 4 4-4 4 4"/></svg>
          导入 / 导出
        </button>
      </div>
      <button type="button" id="ts-logout">退出登录</button>
    </nav>
    <div class="ts-bar">
      <button id="ts-back" type="button" hidden><span aria-hidden="true"></span>返回</button>
      <h3 id="ts-page-title" tabindex="-1"></h3>
    </div>
    <button type="button" id="ts-close" aria-label="关闭" title="关闭">
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20"><path d="M5 5l10 10m0-10L5 15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
    </button>
    <form class="ts-form" id="ts-form" novalidate>
      <section class="ts-panel" id="ts-theme-panel" aria-labelledby="ts-theme-toggle" hidden>
        <div class="ts-card">
          <h4>主题 <span id="ts-theme-current"></span></h4>
          <div class="ts-themes" id="ts-themes"></div>
          <p class="ts-hint">主题与布局随账号同步。</p>
          <div id="ts-layout-settings" hidden>
            <label class="ts-row ts-static" for="ts-layout">控制台布局
              <select class="ts-select" id="ts-layout" aria-describedby="ts-layout-hint">
                <option value="auto">随主题</option>
                <option value="classic">经典</option>
                <option value="compact">极简（窄屏）</option>
                <option value="workbench">工作台（宽屏）</option>
              </select>
            </label>
            <p class="ts-hint" id="ts-layout-hint" aria-live="polite"></p>
          </div>
        </div>
        <div class="ts-card">
          <div class="ts-row ts-static">
            <span>悬停预览</span>
            <span class="ts-tail">
              <select class="ts-select" id="ts-preview-delay" aria-label="侧栏悬停预览延迟">
                <option value="off">关闭</option>
                <option value="1">1 秒</option>
                <option value="2">2 秒</option>
                <option value="3">3 秒</option>
              </select>
            </span>
          </div>
          <p class="ts-hint" id="ts-preview-hint">鼠标在侧栏的服务器或「最近」一行上停多久，才弹出最后一条消息。手机没有悬停，默认关闭。</p>
          <div class="ts-row ts-static">
            <span>记住侧栏视图</span>
            <span class="ts-tail">
              <button class="ts-switch" type="button" role="switch" id="ts-sidebar-memory" aria-checked="false"
                title="按 pane 记住侧栏视图" aria-label="按 pane 记住侧栏视图"></button>
            </span>
          </div>
          <p class="ts-hint" id="ts-sidebar-hint">关闭时每次进控制台都从会话列表开始；开启后每个 pane 记住自己上次是会话列表还是文件面板（含目录）。</p>
        </div>
      </section>
      <section class="ts-panel ts-card" id="ts-session-panel" aria-labelledby="ts-session-toggle" hidden>
        <button type="button" class="ts-row ts-link" data-manager="shares"><span>分享链接</span><span class="ts-go" aria-hidden="true"></span></button>
      <div class="ts-row ts-static"><span>默认会话界面</span></div>
      <p class="ts-hint">新建会话时仍可单独选择。Hermes 只切换普通消息的发送方式，斜杠命令始终走终端。</p>
      <div id="ts-interface-rows"></div>
      <p class="ts-state" id="ts-interface-state" role="status"></p>
      </section>
      <section class="ts-panel ts-card" id="ts-direct-panel" aria-labelledby="ts-direct-toggle" hidden>
        <button type="button" class="ts-row ts-link" data-manager="server"><span>主机列表</span><span class="ts-go" aria-hidden="true"></span></button>
        <button type="button" class="ts-row ts-link" data-manager="node"><span>子节点</span><span class="ts-go" aria-hidden="true"></span></button>
        <button type="button" class="ts-row ts-link" data-manager="imported"><span>导入的分享</span><span class="ts-go" aria-hidden="true"></span></button>
        <button type="button" class="ts-row ts-link" data-manager="snapshot"><span>对话快照与恢复</span><span class="ts-go" aria-hidden="true"></span></button>
        <button type="button" class="ts-row ts-link" data-manager="sleep"><span>会话休眠</span><span class="ts-go" aria-hidden="true"></span></button>
        <h4>直连地址</h4>
        <p class="ts-hint" id="ts-direct-hint">同一局域网或 Tailscale 里可以直接连服务器，传输不经过 Cloudflare（没有 100MB / 125 秒限制）。</p>
        <div class="ts-row ts-static">
          <span>文件下载走直连源站</span>
          <span class="ts-tail">
            <button class="ts-switch" type="button" role="switch" id="ts-transfer-direct" aria-checked="true"
              title="下载文件时把字节改走局域网 / Tailscale 源站" aria-label="文件下载走直连源站"></button>
          </span>
        </div>
        <p class="ts-hint" id="ts-transfer-hint">只管本机 / SSH 主机的下载：开着时下载会先探测一次直连地址，
          把字节改走局域网 / Tailscale；关掉就一律走当前页面（通常是 Cloudflare）。
          子节点的 pane 不受这个开关影响 —— 它按子节点自己的线路走（先域名，域名不通再试它的内网地址）。</p>
        <div class="ts-btns"><button class="ts-btn" type="button" id="ts-direct-forget">清除记住的直连源站</button></div>
        <p class="ts-state" id="ts-direct-state" role="status"></p>
        <div id="ts-direct-list"></div>
      </section>
      <section class="ts-panel ts-card" id="ts-harness-panel" aria-labelledby="ts-harness-toggle" hidden>
        <details id="harness-panel">
          <summary hidden>harness管理</summary>
          <div class="harness-row"><select id="harness-host" aria-label="选择服务器"></select>
            <button class="ts-btn" id="harness-refresh" type="button">刷新版本</button></div>
          <div id="harness-status" role="status"></div>
          <div id="harness-preview" hidden>
            <span id="harness-job" role="status"></span> <span id="harness-elapsed"></span>
            <pre id="harness-log" aria-label="升级命令输出" hidden></pre>
          </div>
          <div id="harness-batch" role="status"></div>
          <progress id="harness-progress" aria-label="批量重启进度" hidden></progress>
          <pre id="harness-results" hidden></pre><div id="harness-rows"></div>
        </details>
      </section>
      <section class="ts-panel ts-card" id="ts-child-panel" aria-labelledby="ts-child-toggle" hidden>
        <div class="ts-summary" id="ts-child-count"></div>
        <h4>允许其他主机接入</h4>
        <p class="ts-hint">把本机的窗格交给另一个控制台。生成一串 auth key 给它：能做什么、能看哪些窗格、多久失效，都由这里决定，随时可以吊销。
          「发消息」等于把你的键盘交给对方，「文件读写」等于把整台机器的文件给它看和改 —— 只给信得过的控制台。</p>
        <p class="ts-hint">本机允许外部做哪些事 —— 勾上就同时是「允许」和「签给这把 key 的权限」；取消勾选后，
          连已经签出去的 auth key 也立刻失效。「只能看」永远都有。</p>
        <div class="ts-scopes">
          <label><input type="checkbox" data-policy="input"> 发消息 / 按键</label>
          <label><input type="checkbox" data-policy="files"> 文件读写</label>
          <label><input type="checkbox" data-policy="admin"> 管理会话 + 终端</label>
        </div>
        <p class="ts-state" id="ts-child-policy-state" role="status"></p>
        <label class="ts-field">有效期
          <select id="ts-child-ttl" aria-label="auth key 有效期">
            <option value="3600">1 小时</option>
            <option value="86400" selected>1 天</option>
            <option value="604800">7 天</option>
            <option value="2592000">30 天</option>
            <option value="0">永久</option>
          </select>
        </label>
        <label class="ts-field">范围
          <select id="ts-child-range" aria-label="共享哪些窗格">
            <option value="all" selected>全部窗格</option>
            <option value="pick">只给这几个</option>
          </select>
        </label>
        <label class="ts-field" id="ts-child-picks" hidden>窗格编号（逗号分隔，写 #12 或 %12 都行）
          <input id="ts-child-panes" placeholder="#12, #14" autocomplete="off" spellcheck="false">
        </label>
        <div class="ts-btns"><button class="ts-btn primary" type="button" id="ts-child-create">生成 auth key</button></div>
        <p class="ts-state" id="ts-child-state" role="status"></p>
        <div id="ts-child-issued"></div>
        <div class="ts-keys" id="ts-child-keys"></div>
      </section>
      <section class="ts-panel ts-card" id="ts-tunnel-panel" aria-labelledby="ts-tunnel-toggle" hidden>
        <p class="ts-hint">通过 Cloudflare 快速隧道临时从公网访问控制台，用完请关闭。
          <strong>只改变可达性，登录照旧要密码。</strong></p>
        <div class="ts-tabs" role="group" aria-label="公网地址（零配置）">
          <button type="button" id="ts-tunnel-start">开一个临时地址</button>
          <button type="button" id="ts-tunnel-stop">关掉</button>
        </div>
        <p class="ts-state" id="ts-tunnel-state" role="status"></p>
        <p class="ts-hint" id="ts-tunnel-tailnet"></p>
      </section>
      <section class="ts-panel" id="ts-plugin-panel" aria-labelledby="ts-plugin-toggle" hidden>
        <button type="button" class="ts-btn ts-ext-featured" id="ts-extensions">
          <span class="ts-ext-featured-icon" aria-hidden="true">Aa</span>
          <span class="ts-ext-featured-main">
            <strong>扩展中心</strong>
            <span class="ts-ext-featured-sub">主题 · 动作 · 分类浏览</span>
            <span class="ts-ext-palette" aria-hidden="true"><span style="background:linear-gradient(90deg,#101B1A 50%,#84E3C2 50%)"></span><span style="background:linear-gradient(90deg,#FFFFFF 50%,#09549C 50%)"></span><span style="background:linear-gradient(90deg,#0D1420 50%,#8FC1FF 50%)"></span><span style="background:linear-gradient(90deg,#FFF7F9 50%,#A4134F 50%)"></span></span>
          </span>
          <span class="ts-go" aria-hidden="true"></span>
        </button>
        <div class="ts-summary" id="ts-plugins-count"></div>
        <div class="ts-plugins" id="ts-plugins"><p class="ts-hint">读取中…</p></div>
      </section>
      <section class="ts-panel ts-card" id="ts-bots-panel" aria-labelledby="ts-bots-toggle" hidden>
        <div id="ts-bots">
          <div id="ts-bot-directory">
            <button type="button" class="ts-row ts-link" id="ts-bot-new">添加机器人<span class="ts-go" aria-hidden="true"></span></button>
            <label class="ts-field" id="ts-bot-search" hidden>查找机器人
              <input type="search" id="ts-bot-filter" placeholder="名称或编号" autocomplete="off">
            </label>
            <div class="ts-summary" id="ts-bots-count"></div>
            <div id="ts-bot-list"></div>
          </div>
          <div class="ts-bot-page" id="ts-bot-detail" hidden></div>
        </div>
        <div class="ts-bot-page" id="ts-bot-create" hidden>
        <p class="ts-hint">可用 Webhook 推送，或通过 MCP、HTTP 主动收取。联系 Agent 需单独授权。</p>
        <label class="ts-field">名字（小写字母、数字、连字符）
          <input id="ts-bot-name" type="text" maxlength="24" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="dot">
        </label>
        <label class="ts-field">Webhook 地址（可选）
          <input id="ts-bot-webhook" type="url" maxlength="500" autocomplete="off" placeholder="https://">
        </label>
        <div class="ts-notice">
          <button type="button" class="ts-row ts-notice-toggle" id="ts-new-mail-toggle" role="switch"
              aria-checked="false" aria-controls="ts-new-mail-fields">邮件通知<span class="ts-switch" aria-hidden="true"></span></button>
          <div id="ts-new-mail-fields" hidden>
            <label class="ts-field">通知邮箱
              <input id="ts-bot-email" type="email" maxlength="200" autocomplete="off" placeholder="name@example.com"
                aria-invalid="false" aria-describedby="ts-new-mail-help" disabled>
            </label>
            <p class="ts-hint" id="ts-new-mail-help">仅发送请求编号，需先配置发信邮箱。</p>
          </div>
        </div>
        <div class="ts-btns"><button class="ts-btn primary" type="button" id="ts-bot-add">添加</button></div>
        </div>
        <p class="ts-state" id="ts-bot-state" role="status"></p>
        <div id="ts-bot-access-box" hidden>
          <strong id="ts-bot-key-label"></strong>
          <p class="ts-hint">密钥只显示一次，请在返回前保存。</p>
          <textarea id="ts-bot-key" readonly rows="3" autocomplete="off" spellcheck="false" aria-label="Bearer 密钥"></textarea>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary" id="ts-bot-key-copy" command="--copy-bot" commandfor="ts-bot-key">复制密钥</button>
            <button type="button" class="ts-btn" id="ts-bot-key-done">已保存</button>
          </div>
          <div id="ts-bot-signing" hidden>
            <label for="ts-bot-secret">Webhook 签名密钥</label>
            <textarea id="ts-bot-secret" readonly rows="2" autocomplete="off" spellcheck="false"></textarea>
            <div class="ts-btns"><button type="button" class="ts-btn" command="--copy-bot" commandfor="ts-bot-secret">复制签名密钥</button></div>
          </div>
          <p id="ts-bot-copy-state" role="status" class="ts-state"></p>
        </div>
        <div id="ts-bot-guide" hidden>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary" id="ts-bot-copy" command="--copy-bot" commandfor="ts-bot-access">复制使用说明</button>
            <span id="ts-guide-state" role="status" class="ts-state"></span>
          </div>
          <p class="ts-hint">说明不含密钥。可直接发给接入方，凭证请单独配置。</p>
          <textarea id="ts-bot-access" readonly spellcheck="false" autocomplete="off" aria-label="机器人使用说明"></textarea>
        </div>
      </section>
      <section class="ts-panel ts-card" id="ts-mail-panel" aria-labelledby="ts-mail-toggle" hidden>
        <p class="ts-hint">发信邮箱：通知邮件从这里发出，只含请求编号，不含任务内容。<span id="ts-mail-status"></span></p>
        <label class="ts-field">SMTP 主机
          <input id="ts-mail-host" type="text" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="smtp.163.com">
        </label>
        <label class="ts-field">端口（465 或 587）
          <input id="ts-mail-port" type="number" min="1" max="65535" value="465" inputmode="numeric">
        </label>
        <label class="ts-field">发件地址（也是登录账号）
          <input id="ts-mail-user" type="email" maxlength="200" autocomplete="off" placeholder="name@163.com">
        </label>
        <label class="ts-field">授权码
          <input id="ts-mail-password" type="password" maxlength="200" autocomplete="new-password" placeholder="">
        </label>
        <div class="ts-btns"><button class="ts-btn" type="button" id="ts-mail-save">保存发信邮箱</button></div>
        <p class="ts-state" id="ts-mail-state" role="status"></p>
      </section>
      <section class="ts-panel ts-card" id="ts-pw-panel" aria-labelledby="ts-pw-toggle" hidden>
        <p class="ts-hint">当前来源：<span id="ts-pw-source">读取中…</span></p>
        <label class="ts-field">当前密码<input id="ts-pw-current" type="password" autocomplete="current-password"></label>
        <label class="ts-field">新密码<input id="ts-pw-new" type="password" autocomplete="new-password" minlength="6" placeholder="至少 6 位"></label>
        <label class="ts-field">确认新密码<input id="ts-pw-confirm" type="password" autocomplete="new-password" minlength="6"></label>
        <p class="ts-state" id="ts-pw-state" role="status"></p>
        <div class="ts-btns"><button class="ts-btn primary" id="ts-pw-submit" type="submit">修改密码</button></div>
      </section>
      <section class="ts-panel ts-card" id="ts-io-panel" aria-labelledby="ts-io-toggle" hidden>
        <div class="ts-tabs" role="group" aria-label="导入或导出">
          <button type="button" data-ts-tab="export" class="on">导出</button>
          <button type="button" data-ts-tab="import">导入</button>
        </div>

        <div id="ts-export">
          <p class="ts-hint">含服务器凭据、分窗布局与预设。先设一个导出密码，文件用 AES-GCM 加密，密码只在浏览器里使用、不会上传。</p>
          <label class="ts-field">导出密码<input id="ts-export-password" type="password" autocomplete="new-password" minlength="6" placeholder="至少 6 位，导入时要用"></label>
          <div class="ts-btns">
            <button class="ts-btn" type="button" data-ts-export="hosts">导出服务器</button>
            <button class="ts-btn" type="button" data-ts-export="grid">导出分窗布局</button>
            <button class="ts-btn" type="button" data-ts-export="all">全部导出</button>
          </div>
          <p class="ts-state" id="ts-export-state" role="status"></p>
        </div>

        <div id="ts-import" hidden>
          <p class="ts-hint">选之前导出的文件并输入当时的密码。已存在的主机（同地址/端口/用户）会跳过，分窗布局直接覆盖本机。</p>
          <div class="ts-file">
            <button class="ts-btn" type="button" id="ts-import-pick">选择文件</button>
            <span class="ts-file-name" id="ts-import-name">未选择文件</span>
          </div>
          <input id="ts-import-file" type="file" accept=".json,application/json" hidden>
          <label class="ts-field">文件密码<input id="ts-import-password" type="password" autocomplete="current-password" placeholder="导出时设置的密码"></label>
          <div class="ts-btns"><button class="ts-btn primary" type="button" id="ts-import-run">导入</button></div>
          <p class="ts-state" id="ts-import-state" role="status"></p>
        </div>
      </section>
    </form>
    <div id="ts-plugin-view" hidden></div>
  </div>`;

  const EXPORT_FORMAT = 'tmuxweb-config-encrypted';
  const EXPORT_VERSION = 1;
  const EXPORT_ITERATIONS = 250000;
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();

  let dialog = null;
  let navigation;
  let mounted = false;

  const $ = id => document.getElementById(id);

  function note(el, text, kind) {
    if (!el) return;
    el.className = 'ts-state' + (kind ? ` ${kind}` : '');
    el.textContent = text;
  }

  function toBase64(bytes) {
    let out = '';
    for (const byte of bytes) out += String.fromCharCode(byte);
    return btoa(out);
  }

  function fromBase64(text) {
    const raw = atob(text);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
    return out;
  }

  async function exportKey(password, salt) {
    const base = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveKey']);
    return crypto.subtle.deriveKey(
      { name: 'PBKDF2', salt, iterations: EXPORT_ITERATIONS, hash: 'SHA-256' },
      base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  }

  async function encryptBundle(bundle, password) {
    if (!crypto.subtle) throw new Error('这个页面不是安全上下文（需要 https 或 localhost）');
    const salt = crypto.getRandomValues(new Uint8Array(16));
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const key = await exportKey(password, salt);
    const sealed = await crypto.subtle.encrypt(
      { name: 'AES-GCM', iv, additionalData: encoder.encode(EXPORT_FORMAT) },
      key, encoder.encode(JSON.stringify(bundle)));
    return {
      format: EXPORT_FORMAT, version: EXPORT_VERSION, algorithm: 'AES-GCM',
      kdf: { name: 'PBKDF2', hash: 'SHA-256', iterations: EXPORT_ITERATIONS, salt: toBase64(salt) },
      iv: toBase64(iv), payload: toBase64(new Uint8Array(sealed)),
    };
  }

  async function decryptBundle(envelope, password) {
    if (!envelope || envelope.format !== EXPORT_FORMAT) throw new Error('这不是 TmuxWeb 导出的配置文件');
    if (envelope.version !== EXPORT_VERSION) throw new Error(`不支持的配置版本 ${envelope.version}`);
    if (!crypto.subtle) throw new Error('这个页面不是安全上下文（需要 https 或 localhost）');
    const key = await exportKey(password, fromBase64(envelope.kdf.salt));
    let plain;
    try {
      plain = await crypto.subtle.decrypt(
        { name: 'AES-GCM', iv: fromBase64(envelope.iv), additionalData: encoder.encode(EXPORT_FORMAT) },
        key, fromBase64(envelope.payload));
    } catch {
      throw new Error('密码不对，或者文件被改过');
    }
    try {
      return JSON.parse(decoder.decode(plain));
    } catch {
      throw new Error('文件内容不是合法 JSON');
    }
  }

  function download(name, data) {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    if (window.TmuxDownload?.isIOSApp) return TmuxDownload.ask({name, blob});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    return true;
  }

  function readStore(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch {
      return fallback;
    }
  }

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    if (response.status === 401) {
      location.href = '/login';
      throw new Error('登录已失效');
    }
    if (!response.ok) {
      let detail = {};
      try { detail = await response.json(); } catch { /* plain error page */ }
      throw new Error(detail.detail || `HTTP ${response.status}`);
    }
    return response.json();
  }

  async function exportConfig(which) {
    const out = $('ts-export-state');
    const password = $('ts-export-password').value;
    if (password.length < 6) {
      note(out, '导出密码至少 6 位', 'bad');
      $('ts-export-password').focus();
      return;
    }
    note(out, '正在收集并加密…');
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    try {
      const bundle = { app: 'TmuxWeb', exported_at: new Date().toISOString(), scope: which };
      let hostCount = 0;
      if (which !== 'grid') {
        const data = await api('/api/settings/export');
        bundle.hosts = data.hosts || [];
        hostCount = bundle.hosts.length;
      }
      if (which !== 'hosts') {
        bundle.grid = readStore('tmux-grid-v1', null);
        bundle.grid_presets = readStore('tmux-grid-presets-v1', null);
      }
      const saved = await download(`tmuxweb-${which}-${stamp}.tmuxweb.json`, await encryptBundle(bundle, password));
      if (!saved) { note(out, '未导出文件'); return; }
      const panes = (bundle.grid && bundle.grid.panes || []).length;
      note(out, `已加密导出 ${which === 'grid' ? '分窗布局' : which === 'hosts' ? '服务器配置' : '全部'}`
        + `${hostCount ? `（${hostCount} 台主机）` : ''}${panes ? `（${panes} 个窗口）` : ''}，导入需要同一个密码`, 'good');
    } catch (error) {
      note(out, `导出失败：${error.message}`, 'bad');
    }
  }

  async function importConfig() {
    const out = $('ts-import-state');
    const file = $('ts-import-file').files[0];
    const password = $('ts-import-password').value;
    if (!file) { note(out, '先选择要导入的文件', 'bad'); return; }
    if (!password) { note(out, '输入导出时设置的密码', 'bad'); $('ts-import-password').focus(); return; }
    note(out, '正在解密…');
    try {
      let envelope;
      try {
        envelope = JSON.parse(await file.text());
      } catch {
        throw new Error('文件不是合法 JSON');
      }
      const bundle = await decryptBundle(envelope, password);
      const lines = [];
      const created = [];
      if (Array.isArray(bundle.hosts) && bundle.hosts.length) {
        const existing = await api('/api/remote-hosts');
        const known = new Set((existing.hosts || []).map(host => `${host.hostname}|${host.port || 22}|${host.username}`));
        const failures = [];
        let skipped = 0;
        for (const host of bundle.hosts) {
          if (!host || !host.hostname || !host.username) { failures.push('有一条主机记录缺地址或用户名'); continue; }
          const key = `${host.hostname}|${host.port || 22}|${host.username}`;
          if (known.has(key)) { skipped += 1; continue; }
          const body = {
            name: (host.name || host.hostname).slice(0, 64), hostname: host.hostname, port: host.port || 22,
            username: host.username, auth_type: host.auth_type || 'agent', credential: host.credential || '',
            identity_file: host.identity_file || '',
            host_key: host.host_key || '', fingerprint: host.fingerprint || '',
            jump_spec: host.jump_spec || '', verify: false,
          };
          try {
            const saved = await api('/api/remote-hosts', {
              method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
            });
            created.push({ host: saved, source: host });
            known.add(key);
          } catch (error) {
            failures.push(`${host.name || host.hostname}: ${error.message}`);
          }
        }
        // jump chains are saved by id, which changes on import: relink by name
        const byName = new Map(created.map(entry => [entry.source.name || entry.source.hostname, entry.host.id]));
        for (const entry of created) {
          const target = entry.source.jump_name ? byName.get(entry.source.jump_name) : '';
          if (!target || target === entry.host.id) continue;
          try {
            await api(`/api/remote-hosts/${encodeURIComponent(entry.host.id)}`, {
              method: 'PUT', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ jump_host_id: target, verify: false }),
            });
          } catch (error) {
            failures.push(`${entry.source.name}: 跳板链没接上（${error.message}）`);
          }
        }
        lines.push(`主机：新增 ${created.length}，跳过 ${skipped}${failures.length ? `，问题 ${failures.length}` : ''}`);
        if (failures.length) out.title = failures.join('\n');
      }
      if (bundle.grid && bundle.grid.panes) {
        localStorage.setItem('tmux-grid-v1', JSON.stringify(bundle.grid));
        lines.push('分窗布局已覆盖');
      }
      if (bundle.grid_presets) {
        localStorage.setItem('tmux-grid-presets-v1', JSON.stringify(bundle.grid_presets));
        lines.push('分窗预设已覆盖');
      }
      note(out, (lines.length ? lines.join('；') : '文件里没有可导入的内容'), 'good');
    } catch (error) {
      note(out, `导入失败：${error.message}`, 'bad');
    }
  }

  function mountNavigation() {
    const narrow = matchMedia('(max-width: 699px)');
    const menu = $('ts-menu'), form = $('ts-form'), plugin = $('ts-plugin-view');
    const heading = $('ts-page-title'), back = $('ts-back');
    const buttons = [...menu.querySelectorAll('[aria-controls]')];
    const harness = $('harness-panel');
    let selected;
    const loaded = new Set();

    function showPage(button) {
      selected = button;
      for (const item of buttons) {
        const active = item === button;
        $(item.getAttribute('aria-controls')).hidden = !active;
        if (active) item.setAttribute('aria-current', 'page');
        else item.removeAttribute('aria-current');
      }
      dialog.toggleAttribute('data-detail', !!button);
      heading.textContent = button?.textContent.trim() || '';
      back.hidden = !narrow.matches || !selected;
      harness.open = button === $('ts-harness-toggle');
      form.scrollTop = 0;
      if (!button || loaded.has(button)) return;
      loaded.add(button);
      if (button === $('ts-direct-toggle')) loadDirectEntries();
      if (button === $('ts-child-toggle')) {
        loadChildKeys();
        loadChildPolicy();
      }
    }

    // All detail views share the same header, back button and scroll boundary.
    // A refreshed list may replace the opener. Resolve it by id on return.
    const stack = [];
    function push(opener, title, leave) {
      stack.push({opener, title:heading.textContent, scroll:form.scrollTop, leave});
      heading.textContent = title;
      back.hidden = false;
      form.scrollTop = 0;
      back.focus({preventScroll:true});
    }
    function pop(restore = true) {
      const entry = stack.pop();
      if (!entry) return;
      entry.leave();
      heading.textContent = entry.title;
      back.hidden = !stack.length && !narrow.matches;
      if (!restore) return;
      form.scrollTop = entry.scroll;
      const opener = entry.opener;
      const target = opener.isConnected ? opener : opener.id && $(opener.id);
      if (target && target.getClientRects().length) {
        target.focus({preventScroll:true});
        if (!opener.isConnected) target.scrollIntoView({block:'nearest'});
      } else heading.focus({preventScroll:true});
    }
    function resetStack() {
      while (stack.length) pop(false);
    }
    function openView(button, title, render) {
      const content = document.createElement('div');
      push(button, title, () => {
        content.dispatchEvent(new Event('settings-close'));
        plugin.replaceChildren();
        plugin.hidden = true;
        form.hidden = false;
      });
      form.hidden = true;
      plugin.hidden = false;
      plugin.replaceChildren(content);
      plugin.scrollTop = 0;
      render(content);
    }
    function openPlugin(button, render) {
      openView(button, button.closest('.ts-plugin').querySelector('.ts-plugin-name').textContent, render);
    }

    // Reuse the authenticated management UIs. Only local, named pages can be
    // mounted here. In particular never load a user-supplied share URL.
    const pages = {
      shares: '/shares?from=settings',
      server: '/hosts?from=settings&view=server',
      node: '/hosts?from=settings&view=node',
      imported: '/hosts?from=settings&view=imported',
      snapshot: '/hosts?from=settings&view=snapshot',
      sleep: '/hosts?from=settings&view=sleep',
    };
    function openManager(button) {
      const title = button.textContent.trim(), path = pages[button.dataset.manager];
      if (!path) return;
      openView(button, title, root => {
        root.className = 'ts-manager';
        const status = document.createElement('p');
        status.className = 'ts-hint';
        status.role = 'status';
        status.textContent = '读取中…';
        const frame = document.createElement('iframe');
        frame.title = title;
        frame.onload = () => {
          const doc = frame.contentDocument;
          if (!doc?.documentElement.hasAttribute('data-settings-view')) {
            status.textContent = '无法加载，请检查登录状态后重试。';
            frame.hidden = true;
            return;
          }
          status.remove();
          // Reuse this Settings window's palette, including an unsynced theme change.
          for (const attr of ['data-theme','data-orca']) {
            const value = document.documentElement.getAttribute(attr);
            if (value === null) doc.documentElement.removeAttribute(attr);
            else doc.documentElement.setAttribute(attr,value);
          }
          doc.addEventListener('keydown', event => {
            if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing && !doc.querySelector('dialog[open]')) {
              event.preventDefault();
              back.click();
            }
          });
        };
        frame.src = path;
        root.append(status, frame);
      });
    }
    form.addEventListener('click', event => {
      const button = event.target.closest('[data-manager]');
      if (button) openManager(button);
    });
    for (const button of buttons) button.onclick = () => {
      resetStack();
      showPage(button);
      heading.focus({preventScroll:true});
    };
    function goBack() {
      const doc = plugin.querySelector('iframe')?.contentDocument;
      const modal = doc?.querySelector('dialog[open]');
      if (modal) {
        if (modal.requestClose) modal.requestClose();
        else modal.close();
        return;
      }
      if (doc?.querySelector('[data-return-list]')) {
        doc.querySelector('[data-return-list]').click();
        return;
      }
      if (stack.length) return pop();
      const opener = selected;
      showPage(null);
      opener.focus({preventScroll:true});
    }
    back.onclick = goBack;
    dialog.addEventListener('cancel', event => {
      if (stack.length) {
        event.preventDefault();
        goBack();
      }
    });
    dialog.addEventListener('close', resetStack);
    narrow.addEventListener('change', () => {
      if (!dialog.open) return;
      if (!narrow.matches && !selected) showPage(buttons[0]);
      back.hidden = !stack.length && (!narrow.matches || !selected);
      if (selected && (document.activeElement === document.body ||
          (narrow.matches && menu.contains(document.activeElement)))) heading.focus({preventScroll:true});
    });
    return {
      openPlugin, openView, push, pop,
      reset() {
        resetStack();
        loaded.clear();
        showPage(narrow.matches ? null : buttons[0]);
        menu.scrollTop = 0;
      },
    };
  }

  function selectTab(name) {
    for (const button of dialog.querySelectorAll('[data-ts-tab]')) {
      button.classList.toggle('on', button.dataset.tsTab === name);
    }
    $('ts-export').hidden = name !== 'export';
    $('ts-import').hidden = name !== 'import';
  }

  // ---------------------------------------------------------------- sidebar memory
  const SIDEBAR_PREF_KEY = 'tmux-sidebar-memory';

  function paintSidebarPref(enabled) {
    const toggle = $('ts-sidebar-memory');
    if (!toggle) return;
    toggle.setAttribute('aria-checked', enabled ? 'true' : 'false');
    toggle.title = enabled ? '按 pane 记住（点击关闭）' : '不记住（点击开启）';
    toggle.setAttribute('aria-label', toggle.title);
    const hint = $('ts-sidebar-hint');
    if (hint) {
      hint.textContent = enabled
        ? '已开启：每个 pane 记住自己上次是会话列表还是文件面板（含目录），重新打开控制台也恢复。'
        : '关闭时每次进控制台都从会话列表开始；打开后每个 pane 记住自己上次的视图。';
    }
  }

  const PREVIEW_KEY = 'tmux-preview-delay';
  const PREVIEW_VALUES = new Set(['off', '1', '2', '3']);

  let inspectWrites = 0;
  function paintManualInspect(on) {
    window.dispatchEvent(new CustomEvent('tmuxweb:manual-inspect', {detail: on}));
  }

  async function loadExperimentalPrefs() {
    const writes = inspectWrites;
    try {
      const data = await api('/api/prefs');
      if (writes === inspectWrites) paintManualInspect(data.prefs?.manual_inspect === 'on');
    } catch { /* 离线：用本地镜像 */ }
  }

  // ---- 公网地址（零配置隧道）：只读服务端状态，开关走 /api/tunnel
  function paintTunnel(status) {
    const state = $('ts-tunnel-state');
    const tailnet = $('ts-tunnel-tailnet');
    if (!state) return;
    if (!status) { note(state, '读不到状态', 'bad'); return; }
    if (!status.enabled) { note(state, '服务端用 TMUX_WEB_TUNNEL=off 关掉了这个功能', 'bad'); }
    else if (!status.binary) { note(state, '这台机器没装 cloudflared，装了就能一键开', 'bad'); }
    else if (status.running && status.url) {
      state.innerHTML = '运行中：<a href="' + status.url + '" target="_blank" rel="noopener noreferrer">'
        + status.url + '</a>';
      state.className = 'ts-state ok';
    } else if (status.error) { note(state, status.error, 'bad'); }
    else { note(state, '没开（不占资源，也不暴露任何东西）'); }
    if (tailnet) {
      const addresses = (status.tailscale && status.tailscale.addresses) || [];
      tailnet.textContent = addresses.length
        ? '在 tailnet 里可以直接用：' + addresses.map(ip => `http://${ip}:8787`).join(' · ') + '（不需要隧道）'
        : '';
    }
  }

  async function loadTunnel() {
    try { paintTunnel(await api('/api/tunnel')); } catch { paintTunnel(null); }
  }

  async function toggleTunnel(start) {
    const state = $('ts-tunnel-state');
    note(state, start ? '正在和 Cloudflare 握手…' : '正在关…');
    try {
      paintTunnel(await api(start ? '/api/tunnel/start' : '/api/tunnel/stop', {method: 'POST'}));
    } catch (error) {
      note(state, (error && error.message) || '没成功', 'bad');
    }
  }

  function paintPreviewDelay(value) {
    const select = $('ts-preview-delay');
    if (select) select.value = PREVIEW_VALUES.has(value) ? value : '2';
  }

  const TRANSFER_KEY = 'tmuxweb.transfer.direct';

  function paintTransferDirect(on) {
    const toggle = $('ts-transfer-direct');
    if (!toggle) return;
    toggle.setAttribute('aria-checked', on ? 'true' : 'false');
    const hint = $('ts-transfer-hint');
    if (hint) {
      hint.textContent = on
        ? '开着：下载会先探测一次直连地址，然后把字节改走它（浏览器 → 本机直连，不经 CF）。'
        : '关掉：下载一律走当前页面（通常是 Cloudflare），由 CF 转发到本机。';
    }
  }

  async function loadTransferPref(prefs = api('/api/prefs')) {
    let on = true;
    try {
      const route = localStorage.getItem(ROUTE_KEY);
      on = route ? route !== 'cf' : localStorage.getItem(TRANSFER_KEY) !== 'off';
    } catch {}
    paintTransferDirect(on);
    try {
      const data = await prefs;
      const stored = (data.prefs || {}).transfer;
      if (stored === 'on' || stored === 'off') {
        on = stored === 'on';
        try {
          localStorage.setItem(TRANSFER_KEY, on ? 'on' : 'off');
          if (!localStorage.getItem(ROUTE_KEY)) {
            localStorage.setItem(ROUTE_KEY, on ? 'ts' : 'cf');
          }
        } catch {}
        paintTransferDirect(on);
      }
    } catch { /* 离线：用本地镜像 */ }
  }

  const ROUTE_KEY = 'tmuxweb.transfer.route';

  async function toggleTransferDirect() {
    const toggle = $('ts-transfer-direct');
    if (!toggle) return;
    const next = toggle.getAttribute('aria-checked') !== 'true';
    paintTransferDirect(next);
    try { localStorage.setItem(TRANSFER_KEY, next ? 'on' : 'off'); } catch {}
    // 顶栏的「线路」按钮读的是这一条：关掉 = 走当前页面（CF），打开就回到 TS
    try { localStorage.setItem(ROUTE_KEY, next ? 'ts' : 'cf'); } catch {}
    try {
      await api('/api/prefs', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transfer: next ? 'on' : 'off' }),
      });
    } catch {
      note($('ts-direct-state'), '保存到账号失败，已记在本浏览器', 'bad');
    }
  }

  async function loadPreviewPref(prefs = api('/api/prefs')) {
    let stored = '2';
    try { stored = localStorage.getItem(PREVIEW_KEY) || '2'; } catch {}
    paintPreviewDelay(stored);
    try {
      const data = await prefs;
      const server = (data.prefs || {}).preview;
      if (PREVIEW_VALUES.has(server)) {
        try { localStorage.setItem(PREVIEW_KEY, server); } catch {}
        paintPreviewDelay(server);
      }
    } catch { /* offline: the local mirror is what the pages read */ }
  }

  async function savePreviewDelay(value) {
    const next = PREVIEW_VALUES.has(value) ? value : '2';
    paintPreviewDelay(next);
    try { localStorage.setItem(PREVIEW_KEY, next); } catch {}
    try {
      await api('/api/prefs', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ preview: next }),
      });
    } catch {
      note($('ts-preview-hint'), '保存到账号失败，已记在本浏览器', 'bad');
    }
  }

  async function loadSidebarPref(prefs = api('/api/prefs')) {
    let enabled = false;
    try { enabled = localStorage.getItem(SIDEBAR_PREF_KEY) === 'pane'; } catch {}
    paintSidebarPref(enabled);
    try {
      const data = await prefs;
      const stored = (data.prefs || {}).sidebar;
      if (stored === 'pane' || stored === 'none') {
        enabled = stored === 'pane';
        try { localStorage.setItem(SIDEBAR_PREF_KEY, stored); } catch {}
        paintSidebarPref(enabled);
      }
    } catch { /* offline: the local mirror is what the console reads */ }
  }

  async function toggleSidebarMemory() {
    const toggle = $('ts-sidebar-memory');
    if (!toggle) return;
    const next = toggle.getAttribute('aria-checked') !== 'true';
    paintSidebarPref(next);
    try { localStorage.setItem(SIDEBAR_PREF_KEY, next ? 'pane' : 'none'); } catch {}
    try {
      await api('/api/prefs', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sidebar: next ? 'pane' : 'none' }),
      });
    } catch {
      note($('ts-sidebar-hint'), '保存到账号失败，已记在本浏览器', 'bad');
    }
  }

  // ------------------------------------------------- 每 harness 默认界面
  // prefs key interface_defaults 存 JSON 字符串，如
  // {"claude":"structured","hermes":"native"}；没设过的 harness 用原生。
  // Rows come from the server harness_catalog (built-ins + plugin
  // [harness] declarations); this fallback only covers first paint.
  let interfaceCatalog = [
    { id: 'claude', label: 'Claude Code', native_label: '原生 TUI', structured_label: 'ACP 结构化 Chat' },
    { id: 'codex', label: 'Codex', native_label: '原生 TUI', structured_label: '结构化 Chat' },
    { id: 'kimi', label: 'Kimi', native_label: '原生 TUI', structured_label: 'ACP 结构化 Chat' },
    { id: 'agy', label: 'Antigravity (agy)', native_label: '原生 TUI', structured_label: 'ACP 结构化 Chat' },
    { id: 'hermes', label: 'Hermes', native_label: '终端发送', structured_label: '网关发送' },
  ];
  let interfaceDefaults = {};
  let interfaceWrites = 0;

  function parseInterfaceDefaults(raw) {
    const out = {};
    for (const row of interfaceCatalog) out[row.id] = 'native';
    let data = raw;
    if (typeof raw === 'string' && raw.trim()) {
      try { data = JSON.parse(raw); } catch { return out; }
    }
    if (data && typeof data === 'object') {
      for (const { id: name } of interfaceCatalog) {
        if (data[name] === 'native' || data[name] === 'structured') out[name] = data[name];
      }
    }
    return out;
  }

  function paintInterfaceDefaults() {
    const box = $('ts-interface-rows');
    if (!box) return;
    box.innerHTML = interfaceCatalog.map(row => `
      <label class="ts-row ts-static" for="ts-interface-${esc(row.id)}"><span>${esc(row.label || row.id)}</span>
        <span class="ts-tail"><select class="ts-select" id="ts-interface-${esc(row.id)}" data-interface-default="${esc(row.id)}" aria-label="${esc(row.label || row.id)} 默认界面">
          <option value="native">${esc(row.native_label || '原生 TUI')}</option><option value="structured">${esc(row.structured_label || '结构化 Chat')}</option>
        </select></span></label>`).join('');
    for (const row of interfaceCatalog) {
      const select = $('ts-interface-' + row.id);
      if (select) {
        select.value = interfaceDefaults[row.id] || 'native';
        select.addEventListener('change', () => saveInterfaceDefault(row.id, select.value));
      }
    }
  }

  async function loadInterfaceDefaults(prefs = api('/api/prefs')) {
    const writes = interfaceWrites;
    paintInterfaceDefaults();
    try {
      const data = await prefs;
      // 读取期间用户已经改过：别用旧响应盖掉他的选择
      if (writes !== interfaceWrites) return;
      if (Array.isArray(data.harness_catalog) && data.harness_catalog.length) {
        interfaceCatalog = data.harness_catalog;
      }
      interfaceDefaults = parseInterfaceDefaults((data.prefs || {}).interface_defaults);
      paintInterfaceDefaults();
      window.dispatchEvent(new CustomEvent('tmuxweb:interface-defaults',
        { detail: { ...interfaceDefaults } }));
      note($('ts-interface-state'), '');
    } catch (error) {
      if (writes === interfaceWrites) {
        note($('ts-interface-state'), `读取默认界面失败：${error.message}`, 'bad');
      }
    }
  }

  async function saveInterfaceDefault(name, value) {
    if (!interfaceCatalog.some(row => row.id === name)) return;
    if (value !== 'native' && value !== 'structured') return;
    interfaceWrites += 1;
    interfaceDefaults = { ...interfaceDefaults, [name]: value };
    paintInterfaceDefaults();
    // 同页的控制台新建会话立刻沿用新默认，不必等它下次读 prefs
    window.dispatchEvent(new CustomEvent('tmuxweb:interface-defaults',
      { detail: { ...interfaceDefaults } }));
    note($('ts-interface-state'), '正在保存…');
    try {
      await api('/api/prefs', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ interface_defaults: JSON.stringify(interfaceDefaults) }),
      });
      note($('ts-interface-state'), '已保存，新建会话默认沿用；新建时可单次覆盖。', 'good');
    } catch (error) {
      note($('ts-interface-state'), `保存默认界面失败：${error.message}`, 'bad');
      loadInterfaceDefaults();
    }
  }

  // ---------------------------------------------------------------- themes
  function renderLayout(layout = window.TmuxTheme?.getLayout?.()) {
    if (!$('ts-layout-settings')) return;
    $('ts-layout-settings').hidden = !layout?.available;
    if (!layout?.available) return;
    const labels = { classic:'经典', compact:'极简', workbench:'工作台' };
    $('ts-layout').value = layout.preferred;
    const fallback = layout.active === layout.requested ? '' : '（当前屏宽不适用所选布局）';
    $('ts-layout-hint').textContent = '当前：' + labels[layout.active] + fallback + '。布局随账号保存，其他设备会跟着变。';
  }
  function renderThemes() {
    const box = $('ts-themes');
    if (!box || !window.TmuxTheme) return;
    const current = window.TmuxTheme.get();
    const themes = window.TmuxTheme.list();
    box.replaceChildren(...themes.map(theme=>{
      const button=document.createElement('button'), swatch=document.createElement('span'), name=document.createElement('span');
      button.className='ts-theme';button.type='button';button.dataset.theme=theme.name;
      button.setAttribute('aria-pressed',String(theme.name===current));
      button.title=theme.hint;
      swatch.className='ts-swatch';swatch.style.backgroundColor=theme.page;
      swatch.style.boxShadow='inset 0 0 0 2px '+theme.accent;
      name.textContent=theme.label;
      button.append(swatch,name);
      return button;
    }));
    const label = $('ts-theme-current');
    if (label) label.textContent = (themes.find(theme => theme.name === current) || {}).label || '';
    renderLayout();
  }

  function chooseTheme(name) {
    if (!window.TmuxTheme) return;
    window.TmuxTheme.set(name);
    renderThemes();
  }

  // ---------------------------------------------------------------- plugins
  const esc = value => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // Extensions share the existing Settings navigation and never supply DOM or styles.
  function extensionsView(root) {
    const path='/api/extensions/v1/';
    let data, selected='发现', category='全部', pending=false, alive=true;
    // Categories are derived, never stored: kind splits actions from themes, theme.base splits dark/light.
    const categories=['全部','深色主题','浅色主题','动作'];
    const categoryOf=m=>m.kind==='actions'||!m.theme?'动作':m.theme.base==='dark'?'深色主题':'浅色主题';
    root.className='ts-ext';
    root.addEventListener('settings-close',()=>{alive=false;});
    const add=(to,tag,cls,text)=>{
      const el=document.createElement(tag);
      el.className=cls;
      if(text!=null)el.textContent=text;
      to.append(el);
      return el;
    };
    const toolbar=add(root,'div','ts-ext-tools');
    const status=add(root,'p','ts-state');
    status.setAttribute('role','status');
    const body=add(root,'div','ts-ext-body');
    function button(to,text,fn,primary=false){
      const b=add(to,'button','ts-btn'+(primary?' primary':''),text);
      b.type='button';
      b.disabled=pending;
      b.onclick=()=>run(fn);
      return b;
    }
    async function run(fn){
      if(pending || !alive)return;
      pending=true;
      root.setAttribute('aria-busy','true');
      for(const b of root.querySelectorAll('button'))b.disabled=true;
      note(status,'');
      const timer=setTimeout(()=>{if(alive)note(status,'处理中…');},350);
      try{
        await fn();
        if(status.textContent==='处理中…')note(status,'');
      }catch(error){
        note(status,error.message,'bad');
        button(status,'重新加载',load);
      }finally{
        clearTimeout(timer);
        pending=false;
        root.removeAttribute('aria-busy');
        for(const b of root.querySelectorAll('button'))b.disabled=false;
      }
    }
    const source={builtin:'内置',market:'签名目录',local:'本地文件'};
    function summary(row,detail=false){
      const m=row.manifest, section=add(body,'section','ts-card');
      section.dataset.package=m.id;
      const head=add(section,'div','ts-ext-head');
      const tile=add(head,'span','ts-ext-tile',m.theme?'Aa':'↳');
      tile.setAttribute('aria-hidden','true');
      if(row.colors){
        tile.style.backgroundColor=row.colors.surface;
        tile.style.color=row.colors.accent;
      }
      const title=add(head,'div','ts-plugin-main');
      add(title,'strong','',m.name);
      add(title,'div','ts-hint',[source[row.source],categoryOf(m),m.version,row.current?(row.enabled?'已启用':'已停用'):''].filter(Boolean).join(' · '));
      add(section,'p','ts-hint',m.description);
      if(!detail&&m.theme&&row.colors){
        // Palette strip from the already-validated tokens; detail keeps the larger preview below.
        const palette=add(section,'div','ts-ext-palette');
        palette.setAttribute('aria-hidden','true');
        for(const token of ['page','sidebar','bubble','accent'])
          add(palette,'span','').style.backgroundColor=row.colors[token];
      }
      if(detail){
        if(row.colors){
          const preview=add(section,'div','ts-ext-preview'), c=row.colors;
          preview.style.backgroundColor=c.page;
          preview.style.color=c.ink;
          const question=add(preview,'div','','今天的构建进度如何？');
          question.style.backgroundColor=c.bubble;
          add(preview,'strong','','测试已通过').style.color=c.accent;
          add(preview,'small','','等待发布 · 2 分钟前').style.color=c.muted;
        }
        add(section,'p','ts-hint',m.id+' · '+m.license);
        add(section,'p','',row.permissions.join(' · '));
        if(row.added?.length && row.source!=='builtin')add(section,'p','ts-hint','新增权限 · '+row.added.join('、'));
        const details=add(section,'details','ts-hint');
        add(details,'summary','','SHA-256');
        add(details,'code','',row.sha256);
      }
      return add(section,'div','ts-btns');
    }
    async function post(op,payload,revision=data.revision){
      const requestId=Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
      return api(path+op,{method:'POST',headers:{'Content-Type':'application/json',
        'Idempotency-Key':requestId, 'If-Match': '"'+revision+'"'},
        body:typeof payload==='string'?payload:JSON.stringify(payload)});
    }
    async function change(op,payload={},revision=data.revision){
      const result=await post(op,payload,revision);
      if(op==='apply'||op==='index'||op==='sync')category='全部';
      selected=op==='index'||op==='sync'||op.endsWith('uninstall')?'发现':'已安装';
      try{localStorage.setItem('tmux-extension-changed',String(result.revision));}catch{}
      await window.TmuxExtensions.refresh();
      await load();
      const msg={disabled:'已停用',enabled:'已启用',updated:'目录已更新',uninstalled:'已卸载'};
      note(status,op==='apply'?'安装成功，请启用后使用':msg[result.state],'good');
    }
    function reset(){
      toolbar.replaceChildren();
      body.replaceChildren();
      $('ts-plugin-view').scrollTop=0;
    }
    async function plan(payload){
      const result=await post('plan',payload);
      if(!alive)return;
      reset();
      const controls=summary(result,true);
      if(result.source==='local')add(body,'p','ts-hint','此文件没有目录签名。仅允许配色和宿主内置的菜单动作。');
      add(body,'p','ts-hint','安装或更新后默认停用，请核对权限后启用。');
      button(controls,'返回',render);
      button(controls,'确认安装',()=>change('apply',{planId:result.planId},result.revision),true);
    }
    function confirmChange(row,op){
      reset();
      const controls=summary(row,true);
      add(body,'p','ts-hint',op==='rollback'?'回滚到 '+row.previous+' 后需重新启用。':'卸载会停用此扩展。使用中的主题会恢复为默认配色。');
      button(controls,'取消',render);
      button(controls,op==='rollback'?'确认回滚':'确认卸载',()=>change(row.manifest.id+'/'+op),true);
    }
    function importFile(index){
      const file=add(toolbar,'input','');
      file.type='file';file.accept='.json,application/json';file.hidden=true;
      file.oncancel=()=>file.remove();
      file.onchange=()=>run(async()=>{
        const f=file.files[0];
        file.remove();
        if(!f)return;
        if(f.size>(index?1048576:32768))throw Error('文件超过限制');
        const raw=new TextDecoder('utf-8',{fatal:true}).decode(await f.arrayBuffer());
        if(!index)return plan('{"manifest":'+raw+'}');
        reset();
        add(body,'p','ts-hint','导入签名目录 '+f.name+'。已撤回的版本会立即停用。');
        button(toolbar,'取消',render);
        button(toolbar,'校验并更新目录',()=>change('index',raw),true);
      });
      file.click();
    }
    function render(){
      reset();
      for(const filter of ['发现','已安装','更新','开发者']){
        const b=button(toolbar,filter,()=>{selected=filter;render();});
        b.setAttribute('aria-pressed',String(selected===filter));
      }
      if(selected==='更新'&&data.online)button(toolbar,'同步签名目录',()=>change('sync'));
      if(selected==='开发者'){
        add(body,'p','ts-hint','导入 v1 JSON 文件。主题只允许配色，动作只允许引用到草稿或复制 Markdown。');
        const buttons=add(body,'div','ts-btns');
        button(buttons,'导入清单',()=>importFile(false),true);
        if(data.signedIndex)button(buttons,'导入签名目录',()=>importFile(true));
        button(buttons,'操作记录',async()=>{
          const log=await api(path+'audit');
          reset();
          button(toolbar,'返回',render);
          if(!log.items.length)add(body,'p','ts-hint','暂无操作记录');
          for(const row of log.items){
            const card=add(body,'div','ts-card');
            add(card,'strong','',row.id+' · '+row.version);
            add(card,'div','ts-hint',row.operation+' · '+new Date(row.at*1000).toLocaleString());
          }
        });
        return;
      }
      const chips=add(toolbar,'div','ts-ext-cats');
      chips.setAttribute('role','group');
      chips.setAttribute('aria-label','扩展分类');
      for(const name of categories){
        // Filtering is local. Keep the pressed button focused for keyboard navigation.
        const chip=add(chips,'button','ts-btn',name);
        chip.type='button';
        chip.disabled=pending;
        chip.onclick=()=>{
          category=name;
          for(const other of chips.children)other.setAttribute('aria-pressed',String(other.textContent===name));
          show();
        };
        chip.setAttribute('aria-pressed',String(category===name));
      }
      const search=add(toolbar,'input','ts-ext-search');
      search.type='search';search.placeholder='搜索名称、分类、说明或 ID';search.setAttribute('aria-label','搜索扩展');
      function show(){
        body.replaceChildren();
        const terms=search.value.toLowerCase().split(/\s+/);
        const visible=data.packages.filter(row=>{
          const m=row.manifest, cat=categoryOf(m);
          const alias=cat==='动作'?'actions':cat==='深色主题'?'dark 主题':'light 主题';
          const text=[m.name,m.id,m.description,cat,alias].join(' ').toLowerCase();
          if(!terms.every(v=>text.includes(v)))return false;
          if(category!=='全部'&&cat!==category)return false;
          if(selected==='更新'&&!row.update || selected==='已安装'&&!row.current)return false;
          return true;
        });
        function card(row){
          const m=row.manifest, controls=summary(row);
          if(!row.current || row.update)button(controls,row.update?'更新至 '+row.latest:'预览安装',
            ()=>plan({id:m.id,version:row.latest}),true);
          if(row.current){
            button(controls,row.enabled?'停用':'启用',()=>change(m.id+(row.enabled?'/disable':'/enable')),!row.enabled);
            if(row.enabled&&m.theme)button(controls,'应用主题',()=>{chooseTheme(m.id);note(status,'已应用 '+m.name,'good');});
            if(row.previous)button(controls,'回滚',()=>confirmChange(row,'rollback'));
            button(controls,'卸载',()=>confirmChange(row,'uninstall'));
          }
        }
        if(selected==='发现'&&category==='全部'){
          for(const name of categories.slice(1)){
            const group=visible.filter(row=>categoryOf(row.manifest)===name);
            if(!group.length)continue;
            add(body,'h3','ts-ext-group',name+'（'+group.length+'）');
            group.forEach(card);
          }
        }else visible.forEach(card);
        if(!body.children.length)add(body,'p','ts-hint',search.value||category!=='全部'?'没有匹配的扩展':selected==='更新'?'已是最新版本':'暂无已安装扩展');
      }
      search.oninput=show;
      show();
    }
    async function load(){
      data=await api(path+'installed');
      if(alive){note(status,'');render();}
    }
    run(load);
    note(status,'正在加载…');
  }

  function pluginSettings(name) {
    const render=window.TmuxExtensions?.settings?.(name);
    if(name!=='muse'||render)return render;
    return async root=>{
      try {
        if(!window.TmuxMuseAccounts)await import('/assets/muse-accounts.js');
        if(root.isConnected)await window.TmuxMuseAccounts.settings(root);
      }catch(error){root.textContent=error.message;}
    };
  }
  function openPluginSettings(button) {
    const render=pluginSettings(button.dataset.configure);
    if(!render)return;
    navigation.openPlugin(button, render);
  }
  function renderPlugins(list) {
    window.TmuxTranslation?.plugins(list);
    const box = $('ts-plugins');
    if (!box) return;
    const count = $('ts-plugins-count');
    if (count) {
      const on = list.filter(row => row.enabled).length;
      count.textContent = list.length ? `${on} / ${list.length} 已启用` : '没有安装插件';
    }
    if (!list.length) {
      box.innerHTML = '<p class="ts-hint">把插件放到 plugins/&lt;名字&gt;/ 里，重启后就能在这里开关。</p>';
      return;
    }
    box.innerHTML = list.map(row => `
      <div class="ts-plugin${row.enabled ? '' : ' off'}" data-plugin="${esc(row.name)}">
        <div class="ts-plugin-main">
          <span class="ts-plugin-name">${esc(row.display_name || row.name)}</span>${row.version ? '<span class="ts-plugin-ver">'+esc(row.version)+'</span>' : ''}
          ${row.description ? `<p class="ts-hint">${esc(row.description)}</p>` : ''}
          ${row.error ? `<p class="ts-state bad">${esc(row.error)}</p>` : ''}
        </div>
        ${pluginSettings(row.name)?`<button type="button" class="ts-plugin-config" data-configure="${esc(row.name)}"
          aria-label="${esc(row.display_name||row.name)}设置" title="插件设置" ${row.enabled?'':'disabled'}>
          <svg class="ico" width="18" height="18" aria-hidden="true"><use href="#i-gear"/></svg></button>`:''}
        <button class="ts-switch" type="button" role="switch" data-toggle="${esc(row.name)}"
          aria-checked="${row.enabled ? 'true' : 'false'}"
          title="${row.enabled ? '停用' : '启用'}" aria-label="${row.enabled ? '停用' : '启用'} ${esc(row.display_name || row.name)}"
          ${row.error && !row.loaded ? 'disabled' : ''}></button>
      </div>`).join('');
  }

  // ---------------------------------------------------------------- external bots
  const relayLabels = {send_agent:'发送与委派', ask_agent:'提问', send_file:'上传文件'};
  function pickedRoutes(panel) {
    return [...panel.querySelectorAll('[data-target]:checked')].map(box=>box.value);
  }

  function showPicked(panel) {
    const picked = pickedRoutes(panel);
    panel.querySelector('[data-picked-count]').textContent = picked.length ? `待授权 ${picked.length} 个` : '可选多个会话';
    panel.querySelector('.ts-picked').innerHTML = picked.map(target=>
      `<button type="button" data-unpick="${target}" aria-label="移除待选 ${target}"><b>${target}</b><span>移除 ×</span></button>`).join('');
    panel.querySelector('[data-route-add]').textContent = picked.length ? `授权所选（${picked.length}）` : '授权所选';
  }

  function continuePicking(panel, focus) {
    const search = panel.querySelector('[data-route-number]');
    if (search.value) {
      search.value = '';
      filterRoutes(panel);
    }
    if (focus) search.focus();
  }

  // An alias is searchable metadata only. PUT always uses the direct checkbox value.
  const routeViews = new WeakMap();
  const routeHandle = /^@?([a-z][a-z0-9]{1,15})[#:/]([1-9]\d{0,4})$/;
  function filterRoutes(panel) {
    const query = panel.querySelector('[data-route-number]').value.trim().toLowerCase();
    const terms = window.TmuxSearch?.tokens(query) ?? query.split(/\s+/);
    const list = panel.querySelector('.ts-targets');
    if (!list.querySelector('p')) return;
    let count = 0;
    for (const row of list.querySelectorAll('label')) {
      const match = terms.every(term => {
        const handle = routeHandle.exec(term);
        if (handle) return row.aliases.includes(handle[1]+'#'+handle[2]);
        if (/^#?\d+$/.test(term)) return row.dataset.number.startsWith(term.replace(/^#/, ''));
        return window.TmuxSearch?.matches(row.searchText,term) ?? row.searchText.includes(term);
      });
      row.hidden = !match;
      if (match) count++;
    }
    list.scrollTop = 0;
    const empty = list.querySelector('p');
    empty.hidden = count > 0;
    const handle = routeHandle.exec(query);
    if (!count) {
      const key = handle && handle[1]+'#'+handle[2];
      empty.textContent = key && routeViews.get(panel)?.federated.has(key)
        ? key+' 尚未匹配到可授权的直属 Agent，请检查对应的主机连接。'
        : '没有匹配的会话。仅显示本机和直属主机的 Agent。';
    }
    panel.querySelector('[data-route-count]').textContent = count ? `找到 ${count} 个会话` : '';
  }

  function routeChoices(panel, hosts) {
    const list = panel.querySelector('.ts-targets');
    const previous = routeViews.get(panel);
    const federated = new Set();
    const choices = [];
    for (const host of hosts) {
      if (host.kind === 'fed') {
        for (const p of host.panes || []) {
          const prefix = p.prefix || host.prefix;
          if (prefix && p.number) federated.add((prefix+'#'+p.number).toLowerCase());
        }
        continue;
      }
      for (const p of host.panes || []) {
        if (p.prefix || !/^[1-9]\d{0,4}$/.test(p.number) || !['hermes','kimi','codex','claude'].includes(p.provider)) continue;
        if (host.status === 'offline' && !p.search_aliases?.length) continue;
        const target = '#'+p.number;
        const title = window.TmuxRecents?.displayName?.(p) || p.custom_name || p.title || p.session || p.target;
        const aliases = (p.search_aliases || []).map(a=>a.toLowerCase());
        const detail = [...aliases,host.name || host.id,p.session,p.provider].filter(Boolean).join(' · ');
        const searchText = [target,title,detail,p.custom_name,p.title,p.window_name,p.target,p.path].join(' ').toLowerCase();
        choices.push({target,number:p.number,id:p.id,title:title || p.provider,aliases,detail,searchText,offline:host.status==='offline'});
      }
    }
    const signature = JSON.stringify([choices,[...federated]]);
    if (previous?.signature === signature) return;
    const selected = new Set(pickedRoutes(panel));
    const scroll = list.scrollTop;
    const focus = list.contains(document.activeElement) && document.activeElement.value;
    const granted = previous?.granted || new Set();
    routeViews.set(panel,{signature,granted,federated});
    const rows = choices.sort((a,b)=>b.number-a.number).map(choice=>{
      const {target,number,title,aliases,detail,searchText,offline} = choice;
      const row = document.createElement('label');
      row.dataset.number = number;
      row.searchText = searchText;
      row.aliases = aliases;
      row.innerHTML = `<input type="checkbox" data-target value="${target}">
        <span><b>${target} · ${esc(title)}</b><small>${esc(detail)}</small></span><em hidden>已授权</em>`;
      const box = row.querySelector('input');
      box.disabled = offline;
      box.checked = !offline && selected.has(target);
      if (offline) row.querySelector('small').append(' · 直属连接离线');
      row.querySelector('em').hidden = !granted.has(target);
      return row;
    });
    list.replaceChildren(...rows,document.createElement('p'));
    filterRoutes(panel);
    list.scrollTop = scroll;
    if (focus) list.querySelector(`[data-target][value="${CSS.escape(focus)}"]`)?.focus({preventScroll:true});
    showPicked(panel);
  }

  function renderRoutes(panel, agents) {
    const granted = new Set(agents.map(agent=>agent.target));
    const view = routeViews.get(panel);
    if (view) view.granted = granted;
    for (const row of panel.querySelectorAll('.ts-targets label')) {
      row.querySelector('em').hidden = !granted.has('#'+row.dataset.number);
    }
    panel.querySelector('[data-routes]').innerHTML=agents.length ? `<strong>已授权 ${agents.length} 个</strong>` + agents.map(row=>
      `<div class="ts-route"><span>${esc(row.target)} · ${esc(row.provider)} · ${esc(row.tools.map(k=>relayLabels[k]).join('、'))}</span>
      <button type="button" class="ts-btn danger" data-revoke="${esc(row.target)}">撤销</button></div>`).join('') :
      '<p class="ts-hint">尚未授权任何会话</p>';
  }

  async function botRoutes(panel, action, revoke) {
    if (panel.dataset.busy) return;
    const name = panel.closest('[data-bot]').dataset.bot;
    const url = '/api/ext-bots/'+encodeURIComponent(name)+'/relay';
    const state = panel.querySelector('[data-route-note]');
    const checks = [...panel.querySelectorAll('.ts-choice input')];
    const targets = revoke ? [revoke] : pickedRoutes(panel);
    const tools = revoke ? [] : checks.filter(c=>c.checked).map(c=>c.value);
    if (action) {
      if (!targets.length) return note(state, '请先勾选目标会话', 'bad');
      if (!revoke && !tools.length) return note(state, '请至少勾选一项权限', 'bad');
      if (!confirm(revoke ? `撤销 ${name} 对 ${revoke} 的授权？` :
          `允许 ${name} 联系 ${targets.join('、')}？\n${tools.map(k=>relayLabels[k]).join('、')}\n仅替换所选会话原有的权限。`)) return;
    }
    panel.dataset.busy='1';
    panel.querySelectorAll('fieldset,button').forEach(b=>b.disabled=true);
    note(state, action?'正在核对授权…':'读取中…');
    try {
      if (!action) {
        const hosts = window.TmuxSidebar?.hosts;
        if (hosts?.length) routeChoices(panel,hosts);
        const [access, catalog] = await Promise.allSettled([api(url), api('/api/hosts')]);
        // A sidebar update during either read is newer than the initial snapshot.
        const current = window.TmuxSidebar?.hosts;
        if (current !== hosts && current?.length) routeChoices(panel,current);
        else if (catalog.status === 'fulfilled') routeChoices(panel,catalog.value.hosts);
        else if (!hosts?.length) panel.querySelector('.ts-targets').textContent = '会话列表加载失败，请重新展开。';
        if (access.status === 'rejected') throw access.reason;
        renderRoutes(panel,access.value.agents);
        return note(state,'');
      }
      const failed = [];
      let latest;
      for (const [index,target] of targets.entries()) {
        if (!revoke) note(state,`正在授权 ${target}（${index+1}/${targets.length}）`);
        try {
          latest = await api(url,{method:'PUT',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({target,tools})});
          const box = panel.querySelector(`[data-target][value="${target}"]`);
          if (box) box.checked = false;
        } catch (error) { failed.push(target+' '+error.message); }
      }
      if (latest) renderRoutes(panel,latest.agents);
      showPicked(panel);
      if (!revoke) {
        panel.querySelector('[data-route-number]').value='';
        filterRoutes(panel);
      }
      if (failed.length) return note(state,`成功 ${targets.length-failed.length}/${targets.length}，未完成 ${failed.join('、')}`, 'bad');
      note(state, revoke?'已撤销':`已授权 ${targets.length} 个会话，可继续添加`, 'good');
    } catch (e) {note(state,e.message,'bad');}
    finally {
      delete panel.dataset.busy;
      panel.querySelectorAll('fieldset,button').forEach(b=>b.disabled=false);
    }
  }

  let botLoad = 0, bots = new Map(), activeBot = '';
  function filterBots() {
    const query = $('ts-bot-filter').value.toLowerCase().trim();
    const rows = $('ts-bot-list').querySelectorAll('[data-open-bot]');
    let shown = 0;
    for (const row of rows) {
      const match = !query || (window.TmuxSearch?.matches(row.dataset.search,query) ?? row.dataset.search.includes(query));
      row.hidden = !match;
      if (match) shown++;
    }
    $('ts-bots-count').textContent = !rows.length ? '' :
      !shown ? '没有匹配的机器人' : query ? shown + ' / ' + rows.length : rows.length + ' 个机器人';
  }

  const botLabel=bot=>bot.display_name||bot.name;
  function renderBots(list) {
    bots = new Map(list.map(bot=>[bot.name,bot]));
    $('ts-bot-search').hidden = !list.length;
    $('ts-bot-list').innerHTML = list.length ? list.map(bot => `
      <button type="button" class="ts-row ts-link" data-open-bot="${esc(bot.name)}"
          id="ts-bot-item-${esc(bot.name)}" data-search="${esc((bot.name+" "+botLabel(bot)).toLowerCase())} #${esc(bot.number)}">
        <span class="ts-bot-item"><strong>${esc(botLabel(bot))} · #${esc(bot.number)}</strong>
          <small><span class="ts-id">${bot.display_name?esc(bot.name)+' · ':''}</span>${bot.waiting ? esc(bot.waiting)+' 条待处理' : bot.seen ? '最近访问 '+new Date(bot.seen*1000).toLocaleString() : '尚未连接'}</small>
        </span><span class="ts-go" aria-hidden="true"></span>
      </button>`).join('') : '<p class="ts-hint">还没有登记外部机器人。</p>';
    filterBots();
    if (activeBot && bots.has(activeBot) && !$('ts-bot-detail').querySelector('.ts-relay:not([hidden]),.ts-slack')) {
      renderBotDetail(bots.get(activeBot));
    }
  }

  function openBot(button) {
    const bot = bots.get(button.dataset.openBot);
    activeBot = bot?.name || '';
    const view = $(bot ? 'ts-bot-detail' : 'ts-bot-create');
    const directory = $('ts-bot-directory');
    if (bot) renderBotDetail(bot);
    else newBotMail(false);
    note($('ts-bot-state'), '');
    navigation.push(button, bot ? botLabel(bot)+' · #'+bot.number : '添加机器人', () => {
      activeBot = '';
      clearBotKey();
      note($('ts-bot-state'), '');
      view.hidden = true;
      $('ts-bot-detail').replaceChildren();
      directory.hidden = false;
    });
    directory.hidden = true;
    view.hidden = false;
  }

  // No credential, form value, display alias or page query can enter a manifest.
  function slackManifests(name, kind, callback) {
    const privateRoom = kind !== 'public';
    const initial = {
      display_information:{name:'TW Bridge '+name},
      features:{bot_user:{display_name:'tw-'+name,always_online:false}},
      oauth_config:{scopes:{bot:['chat:write', privateRoom ? 'groups:history' : 'channels:history']}}
    };
    const event = privateRoom ? 'message.groups' : 'message.channels';
    const complete = {...initial,settings:{event_subscriptions:{request_url:callback,bot_events:[event]}}};
    return {event, initial, complete, create:'https://api.slack.com/apps?new_app=1&manifest_json='+
      encodeURIComponent(JSON.stringify(initial))};
  }

  function openSlack(button) {
    const name = activeBot, main = button.closest('[data-bot-main]');
    const path = '/api/ext-bots/'+encodeURIComponent(name)+'/slack';
    const callback = location.protocol === 'https:' ? location.origin+path+'/events' : '';
    const panel = document.createElement('div');
    panel.className = 'ts-slack';
    panel.innerHTML = `
      <p class="ts-hint">每个机器人使用独立的 Slack 应用。选专用频道，频道成员可见主聊新消息。分聊和文件保持原通路。</p>
      <div class="ts-slack-checks" role="group" aria-label="连接进度">
        <span>Slack 授权<b data-auth></b></span><span>回调验证<b data-callback></b></span>
        <span>测试发布<b data-post></b></span><span>原线程答复<b data-reply></b></span>
      </div>
      <p class="ts-state" role="status"></p>
      <button type="button" class="ts-btn" data-action="refresh">刷新状态</button>
      <div data-steps hidden>
        <details data-create>
          <summary>创建并安装应用</summary>
          <label class="ts-field" for="ts-slack-kind">频道类型
            <select class="ts-select" id="ts-slack-kind">
              <option value="private">私密频道（推荐）</option><option value="public">公开频道</option>
            </select>
          </label>
          <p class="ts-hint" data-scopes></p>
          <div data-automatic>
            <div data-begin>
              <p class="ts-hint">从 <a href="https://api.slack.com/apps" target="_blank" rel="noopener noreferrer">Slack 应用页 ↗</a> 底部为目标工作区生成短期 App Configuration Access Token。仅本次创建使用。</p>
              <label class="ts-field" for="ts-slack-config">应用配置访问令牌
                <input type="password" id="ts-slack-config" autocapitalize="none" autocomplete="off" spellcheck="false" required minlength="12" maxlength="1024"></label>
              <button type="button" class="ts-btn primary" data-action="start">后台创建 Slack Bridge</button>
            </div>
            <div data-progress hidden>
              <a class="ts-btn primary" data-install target="_blank" rel="noopener noreferrer" hidden>前往 Slack 授权 ↗</a>
              <div data-lookup hidden>
                <label class="ts-field" for="ts-slack-link">目标成员的频道消息链接
                  <input type="url" id="ts-slack-link" placeholder="https://…slack.com/archives/…" autocapitalize="none" autocomplete="off" spellcheck="false" required maxlength="2048"></label>
                <button type="button" class="ts-btn" data-action="lookup">识别频道和成员</button>
              </div>
              <div data-destination hidden>
                <p class="ts-hint" data-target></p>
                <button type="button" class="ts-btn primary" data-action="confirm">确认并启用转发</button>
              </div>
              <p class="ts-hint">请在 15 分钟内完成。可离开本页再返回。取消不会删除 Slack 中已创建的应用。</p>
              <button type="button" class="ts-btn" data-action="cancel">取消设置</button>
            </div>
          </div>
          <details data-manual>
            <summary>手动创建应用</summary>
          <div class="ts-btns">
            <a data-create-link class="ts-btn" target="_blank" rel="noopener noreferrer">创建 Slack Bridge ↗</a>
            <button type="button" class="ts-btn" data-copy-slack="initial">复制初始 Manifest</button>
          </div>
          <p class="ts-hint">在 Slack 选择工作区，检查权限并创建。若未预填，选 From a manifest 并粘贴初始配置。点 Install to Workspace，完成授权后邀请桥接应用和目标成员加入频道。</p>
          <button type="button" class="ts-btn" data-next>已安装，填写连接</button>
          </details>
        </details>
        <details data-connect>
          <summary>手动填写连接</summary>
          <label class="ts-field" for="ts-slack-channel">频道 ID · 频道详情底部
            <input id="ts-slack-channel" autocomplete="off" spellcheck="false" placeholder="C… 或 G…" maxlength="21" required pattern="[CG][A-Z0-9]{5,20}"></label>
          <p class="ts-hint">在目标成员或 Bot 的 Slack 资料中选「复制成员 ID」。桥接应用自己的用户 ID、App ID（A…）、Bot ID（B…）和 TmuxWeb 编号（#…）均不可用。</p>
          <label class="ts-field" for="ts-slack-peer">目标成员 ID
            <input id="ts-slack-peer" autocomplete="off" spellcheck="false" placeholder="U… 或 W…" maxlength="21" required pattern="[UW][A-Z0-9]{5,20}"></label>
          <label class="ts-field" for="ts-slack-token">Bot Token · OAuth &amp; Permissions
            <input type="password" id="ts-slack-token" autocomplete="new-password" placeholder="xoxb-…" required minlength="15" maxlength="505"></label>
          <label class="ts-field" for="ts-slack-secret">Signing Secret · Basic Information
            <input type="password" id="ts-slack-secret" autocomplete="new-password" required minlength="16" maxlength="128"></label>
          <p class="ts-hint">保存后新主聊会转到此频道。只验证令牌身份，签名密钥在下一步验证。</p>
          <button type="button" class="ts-btn primary" data-action="save">验证并保存</button>
        </details>
        <details data-events>
          <summary>验证回调</summary>
          <p class="ts-hint">先保存密钥。在 Slack 的 Event Subscriptions 开启事件，粘贴回调地址，等待 Verified。订阅下方 Bot 事件并保存。也可以在 App Manifest 中粘贴完整配置。授权变更后按提示重新安装。</p>
          <label class="ts-field" for="ts-slack-url">Request URL<input id="ts-slack-url" readonly></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn" data-copy-slack="url">复制回调</button>
            <button type="button" class="ts-btn" data-copy-slack="event"></button>
            <button type="button" class="ts-btn" data-copy-slack="complete">复制完整 Manifest</button>
          </div>
          <p class="ts-hint">没收到验证？检查 HTTPS 公网可达性、代理和 Signing Secret，在 Slack 重试 URL 验证。</p>
          <button type="button" class="ts-btn" data-action="refresh">检查回调</button>
        </details>
        <details data-test>
          <summary>测试原线程回复</summary>
          <p class="ts-hint">仅发送固定测试，不读取聊天，不关联窗格。请让目标成员在原线程回复 OK。应用间 @ 提及能否唤醒目标 Bot 尚未实测。</p>
          <p class="ts-hint" data-probe></p>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary" data-action="test">发送测试</button>
            <button type="button" class="ts-btn" data-action="refresh">查看答复</button>
          </div>
          <div class="ts-hint" data-recent></div>
        </details>
        <button type="button" class="ts-btn" data-action="remove" hidden>断开 Slack</button>
      </div>
      <label class="ts-field" hidden for="ts-slack-manual">无法自动复制，请手动复制
        <textarea id="ts-slack-manual" readonly rows="5"></textarea>
      </label>`;
    const find = selector => panel.querySelector(selector);
    const field = key => find('#ts-slack-'+key);
    const status = find('[role=status]');
    const steps = find('[data-steps]');
    const warn = '此机器人已配置通用 Webhook，无法同时启用 Slack。原设置保持不变。';
    let revision = '', busy = false, loaded = false, manifests;
    const clear = () => { field('config').value = field('token').value = field('secret').value = ''; };
    const openStep = key => {
      for (const step of steps.querySelectorAll('details')) step.open = step.hasAttribute('data-'+key);
    };
    const build = () => {
      manifests = slackManifests(name, field('kind').value, callback);
      find('[data-scopes]').textContent = '只申请 '+manifests.initial.oauth_config.scopes.bot.join('、')+
        '。更改选择仅更新清单，已安装应用需在 Slack 同步修改。';
      find('[data-create-link]').href = manifests.create;
      find('[data-copy-slack=event]').textContent = '复制 '+manifests.event;
      field('url').value = callback;
      field('manual').parentElement.hidden = true;
    };
    field('kind').onchange = build;
    field('url').onclick = () => field('url').select();
    find('[data-next]').onclick = () => {
      openStep('connect');
      field('channel').focus();
    };
    for (const b of panel.querySelectorAll('[data-copy-slack]')) b.onclick = async () => {
      const copy = {initial:JSON.stringify(manifests.initial,null,2),complete:JSON.stringify(manifests.complete,null,2),
        url:callback,event:manifests.event}[b.dataset.copySlack];
      if (!copy || steps.hidden) return;
      field('manual').parentElement.hidden = true;
      try {
        await navigator.clipboard.writeText(copy);
        note(status,'已复制','good');
        const label = b.textContent;
        if (!b.dataset.copied) {
          b.dataset.copied = 'yes';
          b.textContent = '已复制';
          setTimeout(() => {
            delete b.dataset.copied;
            if (b.textContent === '已复制') b.textContent = label;
          }, 1400);
        }
      } catch {
        field('manual').value = copy;
        field('manual').parentElement.hidden = false;
        field('manual').select();
        field('manual').scrollIntoView({block:'nearest'});
        note(status,'请手动复制下方内容');
      }
    };
    let setup = null, timer;
    const show = (selector, visible) => { find(selector).hidden = !visible; };
    find('[data-install]').href = path+'/install';
    function automatic(data) {
      const previous = setup;
      setup = data.setup || null;
      const phase = setup?.phase;
      if (previous?.id !== setup?.id) {
        clear();
        field('link').value = '';
      }
      if (setup && setup.kind !== field('kind').value) {
        field('kind').value = setup.kind;
        build();
      }
      field('kind').disabled = !!setup;
      show('[data-automatic]', !data.enabled);
      show('[data-begin]', !setup);
      show('[data-progress]', setup);
      show('[data-manual]', !setup);
      for (const key of ['connect','events','test']) show('[data-'+key+']', !setup);
      if (!setup) return;
      if (previous?.phase !== phase) openStep('create');
      show('[data-install]', phase==='install');
      show('[data-action=cancel]', !['creating','saving'].includes(phase));
      show('[data-lookup]', phase==='channel' || phase==='confirm');
      show('[data-destination]', phase==='confirm');
      const hint = {
        creating:'正在创建应用并配置签名回调…',
        failed:'请先在 Slack 应用页检查创建结果，以免重复创建。可取消设置，再手动接入已有应用。',
        install:'已创建应用。请在 Slack 授权安装，完成后返回本页。',
        exchanging:'正在验证 Slack 授权…',
        channel:'请邀请 tw-'+name+' 和目标成员加入专用频道，复制该成员的一条顶层消息链接。',
        lookup:'正在识别目标…',confirm:'请核对下方目标。更换链接后请重新识别。',saving:'正在验证并启用…'
      };
      find('[data-target]').textContent = phase==='confirm'
        ? 'ext:'+name+' → '+setup.team+' / '+setup.channel+' / '+setup.peer+'。频道成员可见后续主聊消息。' : '';
      if (phase==='confirm') field('link').value = '';
      return [setup.app,setup.error,hint[phase]].filter(Boolean).join(' · ');
    }
    field('link').oninput = () => show('[data-destination]',setup?.phase==='confirm' && !field('link').value);
    function schedule() {
      clearTimeout(timer);
      if (!setup || steps.hidden || !panel.isConnected || !panel.getClientRects().length) return;
      if (['creating','exchanging','saving','lookup','install'].includes(setup.phase)) {
        timer = setTimeout(() => {
          if (!panel.isConnected || !panel.getClientRects().length) return;
          if (document.hidden) return schedule();
          handle('poll');
        }, setup.phase==='install' ? 3500 : 1400);
      }
    }
    main.after(panel);
    navigation.push(button, name+' · Slack', () => {
      clearTimeout(timer);
      clear();
      panel.remove();
      main.hidden = false;
      $('ts-bot-state').hidden = false;
    });
    main.hidden = true;
    $('ts-bot-state').hidden = true;

    function paint(data, action) {
      const probe = data.probe, changed = revision !== (data.revision || '');
      revision = data.revision || '';
      const state = (key, ok, yes, no) => {
        const el = find('[data-'+key+']');
        el.textContent = ok ? yes : no;
        el.classList.toggle('ok', !!ok);
      };
      state('auth',data.enabled,'已验证','待授权');
      state('callback',data.callback_at,'已响应验证','待验证');
      state('post',probe?.state === 'posted','已发布',
        ({queued:'已排队',sending:'发送中',failed:'发布失败'})[probe?.state] || '待测试');
      state('reply',probe?.matched_at,'已答复',probe?.state === 'posted'?'等待答复':'待测试');
      if (data.webhook_conflict || bots.get(name)?.webhook_url) {
        steps.hidden = true;
        return note(status,warn,'bad');
      }
      if (!callback) {
        steps.hidden = true;
        return note(status,'请从 Slack 可访问的 HTTPS 地址打开 TmuxWeb。当前页面无法生成有效回调。','bad');
      }
      steps.hidden = false;
      if (!loaded || changed) {
        clear();
        field('channel').value = field('channel').defaultValue = data.channel || '';
        field('peer').value = data.peer || '';
        field('kind').value = data.channel_type === 'public' ? 'public' : 'private';
        build();
        openStep(!data.enabled ? 'create' : data.callback_at || probe ? 'test' : 'events');
      }
      const expired = setup && !data.setup && !data.enabled && action!=='cancel';
      const progress = automatic(data);
      if (setup) {
        state('auth',!!setup.team,'已授权','待授权');
        state('callback',setup.callback,'已响应验证','待验证');
      }
      if (action === 'test') openStep('test');
      if (action === 'save' || action === 'test') {
        find('details[open]').scrollIntoView({block:'nearest'});
      }
      find('[data-action=remove]').hidden = !data.enabled;
      const test = find('[data-action=test]');
      test.textContent = probe ? '重新测试' : '发送测试';
      test.disabled = !data.enabled || ['queued','sending'].includes(probe?.state);
      const failures = {not_in_channel:'请邀请桥接应用加入频道',channel_not_found:'请检查频道 ID 和成员资格',
        missing_scope:'请核对权限并重新安装应用',invalid_auth:'请更新 Bot Token',rate_limited:'Slack 限流，请稍后重试',
        transport_uncertain:'发布结果未知，请先查看频道'};
      const describe = code => failures[code] || code;
      find('[data-probe]').textContent = probe ? '测试 '+probe.id+' · '+
        (probe.matched_at ? '已收到指定成员的原线程答复' : probe.error ? describe(probe.error) :
         probe.state==='posted' ? '尚未收到原线程答复，请检查事件订阅和目标成员 ID' : '请稍后刷新状态')
        : data.enabled ? '仅已保存的频道会收到测试。' : '请先完成连接。';
      find('[data-recent]').replaceChildren(...(data.recent || []).map(row => {
        const line = document.createElement('p');
        const text = row.answered ? (row.handoff==='failed'?'已答复，转发失败':'已答复') :
          ({posted:'已发布',queued:'排队中',sending:'发送中',uncertain:'发送结果未知',failed:'失败',fallback:'回到信箱'})[row.state];
        line.textContent = row.id+' · '+(text || row.state)+(row.error?' · '+describe(row.error):'');
        return line;
      }));
      const label = setup ? progress : action==='test'?'测试已入队，请刷新状态':
        data.enabled?'已配置 · '+data.team+' · '+data.channel:'尚未连接 Slack';
      if (expired) note(status,'后台任务已结束或过期，请先检查 Slack 应用列表，避免重复创建。','bad');
      else if (status.textContent !== label) note(status,label,setup?.error?'bad':'');

      loaded = true;
    }

    async function handle(action) {
      if (busy) return;
      const auto = ['start','lookup','confirm','cancel'].includes(action);
      const body = auto ? {action,id:setup?.id} : {revision,channel_type:field('kind').value};
      if (action==='start' || action==='lookup') {
        const key = action==='start'?'config':'link';
        const input = field(key);
        input.value = input.value.trim();
        if (!input.reportValidity()) return;
        body[key] = input.value;
        if (action==='start') {
          body.kind = field('kind').value;
          clear();
        }
      }
      if (action==='confirm') {
        if (!setup || field('link').value) return;
        body.channel = setup.channel;
        body.peer = setup.peer;
      }
      if (action==='save') {
        for (const key of ['channel','peer','token','secret']) {
          const input = field(key);
          input.value = input.value.trim();
          if (!input.reportValidity()) return;
          body[key] = input.value;
        }
      }
      if (action==='test' && !confirm('向已保存的频道 '+field('channel').defaultValue+' 发送一条固定测试消息？')) return;
      if ((action==='remove' || (action==='save' && revision)) &&
          !confirm('更改连接会让待答问题回到信箱。原 Slack 线程将停止接收回复。继续？')) return;
      busy = true;
      panel.setAttribute('aria-busy','true');
      if (action!=='poll') note(status,'正在处理…');
      const query = '?revision='+encodeURIComponent(revision);
      try {
        let data;
        if (auto) {
          await api(path+'/automatic',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
          data = await api(path,{cache:'no-store'});
        } else if (action==='save') {
          clear();
          data = await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        } else if (action==='remove') {
          data = await api(path+query,{method:'DELETE'});
        } else {
          if (action==='test') await api(path+'/test'+query+'&probe=1',{method:'POST'});
          data = await api(path,{cache:'no-store'});
        }
        if (panel.isConnected) paint(data,action);
      } catch (error) {
        if (!panel.isConnected) return;
        const message = String(error.message || '');
        const hint = message.includes('已有 Webhook') ? warn : action==='start' ?
          '请刷新查看创建状态，核对配置访问令牌。重试前请先检查 Slack 应用列表。' : message.includes('配置已变化') ?
          '配置已变化，请刷新后重试' : action==='save' ? '验证失败，请检查工作区、频道、成员 ID 和密钥后重试' :
          '操作失败，请检查登录和网络并刷新状态';
        note(status,hint,'bad');
        if (action!=='poll') status.scrollIntoView({block:'nearest'});
      } finally {
        busy = false;
        schedule();
        panel.removeAttribute('aria-busy');
      }
    }
    for (const b of panel.querySelectorAll('[data-action]')) b.onclick = () => handle(b.dataset.action);
    panel.onkeydown = event => {
      if (event.key==='Enter' && !event.isComposing && event.target.matches('input:not([readonly])')) {
        event.preventDefault();
        if (event.target!==field('config')) handle(event.target===field('link') ? 'lookup' : 'save');
      }
    };
    handle('refresh');
  }

  function openBotRelay(button) {
    const main = button.closest('[data-bot-main]');
    const panel = main.nextElementSibling;
    navigation.push(button, activeBot + ' · Relay 权限', () => {
      panel.hidden = true;
      main.hidden = false;
      $('ts-bot-state').hidden = false;
    });
    clearBotKey();
    $('ts-bot-state').hidden = true;
    main.hidden = true;
    panel.hidden = false;
    botRoutes(panel,false);
  }

  function botAction(id,label,path) {
    return `<button class="ts-bot-action" type="button" id="ts-bot-${id}" aria-label="${label}" title="${label}">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg></button>`;
  }

  function renderBotDetail(bot) {
    $('ts-bot-detail').innerHTML = `
      <div data-bot="${esc(bot.name)}">
        <div class="ts-plugin" data-bot-main>
        <div class="ts-plugin-main">
          <div class="ts-bot-title" id="ts-bot-title">
            <span class="ts-plugin-name">${esc(botLabel(bot))}</span>
            ${botAction('edit','编辑显示名称','M15 5l4 4M4 16 16.5 3.5a2.83 2.83 0 0 1 4 4L8 20l-5 1z')}
            <span class="ts-plugin-ver">#${esc(bot.number ?? '')}</span>
            <span class="ts-bot-id"${bot.display_name?'':' hidden'}>· ${esc(bot.name)}</span>
          </div>
          <div class="ts-bot-alias" id="ts-bot-editor" hidden>
            <input class="ts-bot-mail" id="ts-bot-alias" type="text" autocomplete="off" maxlength="48"
              aria-label="显示名称，留空恢复接入 ID" placeholder="${esc(bot.name)}" enterkeyhint="done">
            ${botAction('rename','保存名称','M5 12l4 4L19 6')}
            ${botAction('cancel-edit','取消编辑','M6 6l12 12M18 6 6 18')}
          </div>
          <p class="ts-hint">${bot.waiting ? `${bot.waiting} 条请求等它处理` : '信箱是空的'} · ${bot.seen ? '最近来取：' + new Date(bot.seen * 1000).toLocaleString() : '还没来取过'}${bot.webhook_url ? ' · Webhook：' + esc(bot.webhook_url) : ''}</p>
        </div>
        <button class="ts-row ts-link" type="button" id="ts-open-bot-activity">
          <span class="ts-bot-item"><strong>交互记录与任务</strong><small>往来消息、执行进度与领取状态</small></span>
          <span class="ts-go" aria-hidden="true"></span>
        </button>
        <button class="ts-row ts-link" type="button" id="ts-open-bot-guide">
          <span class="ts-bot-item"><strong>使用说明</strong><small>查看与复制 · 不含密钥</small></span>
          <span class="ts-go" aria-hidden="true"></span>
        </button>
        <div class="ts-notice">
          <button type="button" class="ts-row ts-notice-toggle" id="ts-notice-toggle" role="switch"
              aria-checked="${!!bot.notify_email}" aria-controls="ts-notice-fields">邮件通知<span class="ts-switch" aria-hidden="true"></span></button>
          <div class="ts-notice-fields" id="ts-notice-fields" ${bot.notify_email?'':'hidden'}>
            <input class="ts-bot-mail" type="email" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false"
              data-bot-email="${esc(bot.name)}" data-current="${esc(bot.notify_email || '')}" value="${esc(bot.notify_email || bot.paused_email || '')}"
              placeholder="通知邮箱" aria-invalid="false" aria-label="${esc(bot.name)} 的通知邮箱" aria-describedby="ts-notice-help" ${bot.notify_email?'':'disabled'}>
            <button class="ts-btn" type="button" data-bot-email-save="${esc(bot.name)}" disabled>保存</button>
            ${bot.notify_email ? `<button class="ts-btn" type="button" data-bot-test="${esc(bot.name)}">测试通知</button>` : ''}
            ${bot.notify_email && bot.notified ? `<button class="ts-btn" type="button" data-bot-again="${esc(bot.name)}">重发上次通知</button>` : ''}
            <p class="ts-hint" id="ts-notice-help">${bot.notify_email
              ? '关闭后保留地址，清空并保存可移除。'
              : '保存后启用，仅发送请求编号。请先配置发信邮箱。'}</p>
            ${bot.notify_email && bot.notify_error ? `<p class="ts-hint bad">${esc(bot.notify_error)}</p>`
              : bot.notify_email && bot.notified ? `<p class="ts-hint">上次发出 · ${esc(new Date(bot.notified * 1000).toLocaleString())}</p>` : ''}
          </div>
        </div>
        <button class="ts-btn danger" type="button" data-bot-remove="${esc(bot.name)}">移除机器人</button>
        <div class="ts-bot-credentials">
          <p class="ts-hint">Bearer 密钥仅生成时可见。重置后需更新客户端。</p>
          <button type="button" class="ts-btn" data-bot-rotate="${esc(bot.name)}" data-revision="${esc(bot.revision || '')}" data-number="${esc(bot.number)}">重置密钥</button>
          <span role="status" hidden></span>
        </div>
        <button class="ts-row ts-link" type="button" data-open-slack>Slack 通信<span class="ts-go" aria-hidden="true"></span></button>
        <button class="ts-row ts-link" type="button" data-open-relay>Relay 权限<span class="ts-go" aria-hidden="true"></span></button>
        </div>
        <div class="ts-relay" hidden>
          <p class="ts-hint">MCP 地址 <code>${esc(location.origin)}/mcp</code>，使用此机器人的凭证。</p>
          <div data-routes></div>
          <fieldset><legend>目标会话</legend>
            <div class="ts-pick-actions">
              <span aria-live="polite" data-picked-count>可选多个会话</span>
              <button type="button" class="ts-btn" data-route-more>＋ 继续添加</button>
            </div>
            <div class="ts-picked"></div>
            <label class="ts-field">搜索会话<input type="search" autocomplete="off" spellcheck="false"
              placeholder="#618、dev#3、名称或主机" data-route-number></label>
            <div class="ts-targets"><p>读取会话中…</p></div>
            <small aria-live="polite" data-route-count></small>
          </fieldset>
          <fieldset><legend>允许的操作</legend>
            ${Object.entries(relayLabels).map(([key,text])=>`<label class="ts-choice"><input type="checkbox" value="${key}">${text}</label>`).join('')}
          </fieldset>
          <p class="ts-hint">仅授权可信机器人。目标 Agent 可能执行命令。重新授权或撤销后，原任务结果将不可查询。</p>
          <div class="ts-btns"><button type="button" class="ts-btn primary" data-route-add>授权所选</button></div>
          <p role="status" class="ts-state" data-route-note></p>
        </div>
      </div>`;
  }

  async function loadBots() {
    if (!$('ts-bots')) return;
    const request = ++botLoad;
    try {
      const data = await api('/api/ext-bots');
      if (request !== botLoad) return;
      renderBots(data.bots || []);
      paintMail(data.mail || {});
    } catch (error) {
      if (request !== botLoad) return;
      $('ts-bot-list').innerHTML = `<p class="ts-state bad">读取失败：${esc(error.message)}</p>`;
    }
  }

  function paintMail(mail) {
    if (!$('ts-mail-host')) return;
    if (document.activeElement?.id?.startsWith('ts-mail-')) return;
    $('ts-mail-host').value = mail.host || '';
    $('ts-mail-port').value = mail.port || 465;
    $('ts-mail-user').value = mail.user || '';
    $('ts-mail-password').value = '';
    $('ts-mail-password').placeholder = mail.password_set ? '已保存，留空则不改' : '';
    $('ts-mail-status').textContent = mail.ready ? ' 已设置。' : ' 还没设置。';
  }

  async function saveMail() {
    const button = $('ts-mail-save');
    button.disabled = true;
    try {
      const mail = await api('/api/ext-bots/mail', {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({host: $('ts-mail-host').value.trim(), port: Number($('ts-mail-port').value) || 0,
          user: $('ts-mail-user').value.trim(), password: $('ts-mail-password').value})});
      $('ts-mail-password').blur();
      paintMail(mail);
      note($('ts-mail-state'), mail.ready ? '已保存。给机器人设好通知邮箱后点"测试通知"。' : '已保存，但还缺授权码。', mail.ready ? 'ok' : '');
    } catch (error) {
      note($('ts-mail-state'), '保存失败：' + error.message, 'bad');
    } finally {
      button.disabled = false;
    }
  }

  const MAIL_SHAPE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;

  // The address is edited in the row; Save is offered only for a changed value that looks like an address (or is empty).
  function checkBotEmail(input) {
    const value = input.value.trim();
    const valid = !value || MAIL_SHAPE.test(value);
    input.classList.toggle('bad', !valid);
    input.setAttribute('aria-invalid', valid ? 'false' : 'true');
    const save = input.closest('[data-bot]').querySelector('[data-bot-email-save]');
    save.disabled = !valid || value === input.dataset.current;
    return valid;
  }

  function editBotName(editing) {
    const bot=bots.get(activeBot), input=$('ts-bot-alias');
    if(!bot||!input)return;
    $('ts-bot-title').hidden=editing;
    $('ts-bot-editor').hidden=!editing;
    input.value=botLabel(bot);
    $('ts-bot-rename').disabled=true;
    if(editing){
      input.focus();
      input.select();
    }else if(!input.closest('[data-bot-main]').hidden){
      $('ts-bot-edit').focus({preventScroll:true});
    }
  }

  function botAlias(input,bot){
    const name=input.value.trim();
    return name===bot.name?'':name;
  }

  async function renameExternalBot() {
    const input=$('ts-bot-alias'), button=$('ts-bot-rename'), bot=bots.get(activeBot);
    if(!bot||!input||button.disabled||$('ts-bot-editor').hidden)return;
    const cancel=$('ts-bot-cancel-edit');
    input.disabled=button.disabled=cancel.disabled=true;
    try {
      const saved=await api('/api/ext-bots/'+encodeURIComponent(bot.name)+'/display-name',
        {method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({display_name:botAlias(input,bot)})});
      if(bots.get(bot.name)!==bot)return;
      bot.display_name=saved.display_name;
      const row=$('ts-bot-item-'+bot.name);
      if(row){
        row.querySelector('strong').textContent=botLabel(bot)+' · #'+bot.number;
        row.querySelector('.ts-id').textContent=bot.display_name?bot.name+' · ':'';
        row.dataset.search=(bot.name+' '+botLabel(bot)+' #'+bot.number).toLowerCase();
        filterBots();
      }
      if(!input.isConnected||activeBot!==bot.name)return;
      $('ts-bot-title').querySelector('.ts-plugin-name').textContent=botLabel(bot);
      $('ts-bot-title').querySelector('.ts-bot-id').hidden=!bot.display_name;
      if(!input.closest('[hidden]'))$('ts-page-title').textContent=botLabel(bot)+' · #'+bot.number;
      editBotName(false);
      note($('ts-bot-state'), '名称已更新','ok');
    } catch(error) {
      if(input.isConnected)note($('ts-bot-state'),error.message,'bad');
    } finally {
      input.disabled=cancel.disabled=false;
      button.disabled=botAlias(input,bot)===(bot.display_name||'');
    }
  }

  function newBotMail(enabled) {
    const input=$('ts-bot-email');
    $('ts-new-mail-toggle').setAttribute('aria-checked',String(enabled));
    $('ts-new-mail-fields').hidden=input.disabled=!enabled;
    input.setAttribute('aria-invalid','false');
    if(enabled)input.focus();
    else input.value='';
  }

  function toggleBotMail(button) {
    const input=button.closest('.ts-notice').querySelector('[data-bot-email]');
    if(input.dataset.current)return setBotEmail(input,true);
    const enabled=button.getAttribute('aria-checked')!=='true';
    button.setAttribute('aria-checked',String(enabled));
    $('ts-notice-fields').hidden=input.disabled=!enabled;
    if(enabled){
      checkBotEmail(input);
      input.focus();
    }
  }

  async function setBotEmail(input,pause=false) {
    const name = input.dataset.botEmail;
    const address = pause?'':input.value.trim();
    if (input.disabled || address === input.dataset.current) return;
    if (!pause && !checkBotEmail(input)) { note($('ts-bot-state'), '邮箱格式不对', 'bad'); return; }
    const toggle=$('ts-notice-toggle');
    const save=input.closest('.ts-notice').querySelector('[data-bot-email-save]');
    input.disabled=toggle.disabled=save.disabled=true;
    try {
      await api('/api/ext-bots/' + encodeURIComponent(name), {method: 'PATCH', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({notify_email:address,...(pause?{pause:true}:{})})});
      if(input.isConnected && activeBot===name){
        note($('ts-bot-state'), address ? '已开启邮件通知' : '已关闭邮件通知', 'ok');
        await loadBots();
        if(activeBot===name)$('ts-notice-toggle')?.focus({preventScroll:true});
      }else if(!activeBot && dialog.open)await loadBots();
    } catch (error) {
      if(input.isConnected)note($('ts-bot-state'), '设置失败：' + error.message, 'bad');
    } finally {
      if(input.isConnected){
        toggle.disabled=input.disabled=false;
        checkBotEmail(input);
      }
    }
  }

  async function testBotNotice(name, button) {
    button.disabled = true;
    try {
      const sent = await api('/api/ext-bots/' + encodeURIComponent(name) + '/notify-test', {method: 'POST'});
      note($('ts-bot-state'), '测试邮件已交给发信服务器，收件人 ' + sent.to, 'ok');
    } catch (error) {
      note($('ts-bot-state'), '测试失败：' + error.message, 'bad');
    } finally {
      button.disabled = false;
    }
  }

  async function resendBotNotice(name, button) {
    button.disabled = true;
    try {
      const sent = await api('/api/ext-bots/' + encodeURIComponent(name) + '/renotify', {method: 'POST'});
      note($('ts-bot-state'), `已重发请求 ${sent.id} 的通知（${sent.accepted} UTC 被发信服务器接受）`, 'ok');
    } catch (error) {
      note($('ts-bot-state'), '重发失败：' + error.message, 'bad');
    } finally {
      button.disabled = false;
    }
  }

  let botGeneration = 0, copyTimer, issuingKey = false;
  function clearBotKey() {
    botGeneration++;
    clearTimeout(copyTimer);
    $('ts-bot-guide').hidden = $('ts-bot-access-box').hidden = $('ts-bot-signing').hidden = true;
    $('ts-bot-secret').value = '';
    note($('ts-guide-state'), '');
    $('ts-bot-access').value = $('ts-bot-key').value = '';
    $('ts-bot-key-label').textContent = '';
    note($('ts-bot-copy-state'), '');
  }

  // Only public connection details belong in the shareable text, even at key issuance.
  function showBotGuide({name, number}) {
    const base = location.origin + '/bot/' + encodeURIComponent(name) + '/api';
    const field = $('ts-bot-access');
    field.value = [
      `TmuxWeb · ${name}（#${number}）`,
      'MCP  ' + location.origin + '/mcp',
      'Authorization: Bearer <单独配置的机器人密钥>',
      '已有连接请刷新 MCP 工具列表，用 list_agents 查看授权目标。',
      '',
      '必读 · 主聊与分聊收件约定',
      `只发给 #${number} 的新消息被接受后进入该机器人的公共信箱。TmuxWeb 不会自动选择主聊、MCP 安装窗口或当前窗口。`,
      '安装时在机器人端保存主聊的稳定 ID，只允许一个收件程序处理公共信箱。未配置主聊、主聊失效或无法确认归属时，保留待处理，不领取、不转发。',
      '公共信箱按以下顺序调用，均省略 chat_id。chat_id="main" 只查询名为 main 的独立信箱。',
      'receive  {"wait":45}',
      'claim_request  {"id":"<信箱条目编号>"}',
      '确认是新来信后先持久化待投递记录，领取成功才投递到已绑定的主聊，按 id 去重。needs_reply 为 true 时用 reply 回答。',
      '分聊只读自己的信箱，禁止轮询公共信箱。任务回信只回原会话，匹配失败不得转到主聊。此约定须由接收端实现，共用密钥不隔离权限。',
      '',
      '多会话委派',
      '发起任务时，从当前对话读取稳定的 chat_id，每个任务生成唯一的 request_id。保存两者的对应关系，重试沿用原参数。不要用机器人编号或当前窗口猜测收件人。',
      'chat_id 支持 1–128 位英文字母、数字和 _ . : -，request_id 支持 8–80 位英文字母、数字和 _ -。',
      '',
      '机器人端 MCP / OpenAPI（替换示例编号）',
      '机器人密钥调用 send_agent、ask_agent 或 task_create 时必须传 chat_id 和 request_id，禁止传 in_reply_to。以下先举单向通知示例，再演示队列任务的收发。',
      'send_agent  {"target":"#614","chat_id":"side:A","request_id":"notice-001","text":"请查看构建记录"}',
      'task_create  {"target":"#614","chat_id":"side:A","request_id":"build-001","question":"构建并返回产物地址和 SHA-256"}',
      'receive  {"chat_id":"side:A","wait":45}',
      '产物下载只用 TmuxWeb 同源 Bearer 通道，不开临时端口。get_file 列出 files，用原机器人凭证 GET download_path，核对 size、sha256。只支持 MCP 时传 file_id 和 offset=0，逐块解码 content，直到 next_offset 为 null。',
      'get_file  {"chat_id":"side:A","request_id":"build-001"}',
      'task_status  {"chat_id":"side:A","request_id":"build-001"}',
      'claim_request  {"chat_id":"side:A","id":"<信箱条目编号>"}',
      '',
      '收到通知后核对 chat_id 和 request_id，领取成功才转发。领取冲突（409）时跳过。答复来信使用 reply，传 id、claim_token 和 text，沿用领取时的 chat_id 或同样省略。',
      '',
      '仅供执行方参考 · 宿主 MCP（机器人端不要调用）',
      '队列任务用 task_finish 和原 receipt 完成，结果自动回到原信箱。如需另发进度，仅执行方可用宿主 MCP 的 send_agent，将原 request_id 填入 in_reply_to。',
      `send_agent  {"caller":"#614","target":"#${number}","chat_id":"side:A","in_reply_to":"build-001","text":"构建中"}`,
      '仅在正文写编号无法路由。回报被拒绝时核查原任务，不要删掉编号重发。',
      '',
      'HTTP 和 WebSocket',
      '使用相同的 Bearer 请求头和自定义 User-Agent。以下示例对应 side:A，按编号读取、领取和答复时也使用相同的 chat_id 查询参数。',
      'GET ' + base + '/requests?wait=45&chat_id=side%3AA',
      'GET ' + base + '/requests/<id>?chat_id=side%3AA',
      'POST ' + base + '/requests/<id>/claim?chat_id=side%3AA',
      'POST ' + base + '/requests/<id>/reply?chat_id=side%3AA',
      base.replace(/^http/, 'ws') + '/ws?chat_id=side%3AA',
      'OpenAPI  ' + base + '/openapi.json',
      '',
      '支持主动收取或 Webhook 推送。邮件通知可选，仅用于提醒。启用 Webhook 时，使用单独保存的签名密钥校验 X-TmuxWeb-Signature（sha256=HMAC-SHA256(密钥, 原始请求体)）。',
    ].join('\n');
    $('ts-bot-guide').hidden = false;
    field.scrollTop = 0;
  }

  function openBotGuide(button) {
    const bot = bots.get(activeBot);
    if (!bot || issuingKey) return;
    if (!$('ts-bot-guide').hidden) {
      // Keep the one-time credentials available while saving a new key.
      $('ts-bot-copy').focus();
      return;
    }
    const detail = $('ts-bot-detail');
    navigation.push(button, bot.name + ' · 使用说明', () => {
      clearBotKey();
      detail.hidden = false;
      $('ts-bot-state').hidden = false;
    });
    detail.hidden = true;
    $('ts-bot-state').hidden = true;
    showBotGuide(bot);
  }

  function showBotKey(made) {
    clearBotKey();
    const box = $('ts-bot-access-box');
    $('ts-bot-key-label').textContent = made.name + ' · #' + made.number + ' · Bearer 密钥';
    $('ts-bot-key').value = made.token;
    $('ts-bot-secret').value = made.webhook_secret || '';
    $('ts-bot-signing').hidden = !made.webhook_secret;
    showBotGuide(made);
    box.hidden = false;
    $('ts-bot-key-copy').focus({preventScroll:true});
    box.scrollIntoView({block:'center'});
  }

  async function copyBotField(field) {
    if (!field?.value) return;
    const generation = botGeneration;
    const guide = field.id === 'ts-bot-access';
    const state = $(guide ? 'ts-guide-state' : 'ts-bot-copy-state');
    note($('ts-bot-copy-state'), '');
    note($('ts-guide-state'), '');
    clearTimeout(copyTimer);
    try {
      await navigator.clipboard.writeText(field.value);
      if (generation !== botGeneration) return;
      note(state, guide ? '已复制使用说明' : field.id === 'ts-bot-secret' ? '已复制签名密钥' : '已复制密钥', 'good');
      copyTimer = setTimeout(() => note(state, ''), 2500);
    } catch {
      if (generation !== botGeneration) return;
      field.focus();
      field.select();
      note(state, '已选中，请手动复制', '');
    }
  }

  async function rotateBotKey(button) {
    const {botRotate:name, revision, number} = button.dataset;
    if (issuingKey || !confirm(`重置 ${name}（#${number}）的密钥？旧密钥将立即失效。编号、信箱、Relay 权限和 Webhook 签名密钥不变。`)) return;
    const status = button.nextElementSibling;
    status.hidden = true;
    clearBotKey();
    const generation = botGeneration;
    issuingKey = button.disabled = true;
    try {
      const made = await api('/api/ext-bots/' + encodeURIComponent(name) + '/rotate-token', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({revision})});
      if (generation !== botGeneration || !dialog.open) return;
      button.dataset.revision = made.revision;
      note($('ts-bot-state'), '旧密钥已失效，请更新客户端。', 'good');
      showBotKey({...made, name, number});
    } catch (error) {
      status.hidden = false;
      note(status, '重置未确认：' + error.message, 'bad');
    } finally {
      issuingKey = button.disabled = false;
    }
  }

  async function addBot() {
    if (issuingKey) return;
    const generation = botGeneration;
    const input=$('ts-bot-email'), address=input.disabled?'':input.value.trim();
    if(!input.disabled&&!MAIL_SHAPE.test(address)){
      input.setAttribute('aria-invalid','true');
      note($('ts-bot-state'),'请填写有效的通知邮箱，或关闭邮件通知。','bad');
      input.focus();
      return;
    }
    issuingKey = true;
    const name = $('ts-bot-name').value.trim().toLowerCase();
    const button = $('ts-bot-add');
    button.disabled = true;
    try {
      const made = await api('/api/ext-bots', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name, webhook_url: $('ts-bot-webhook').value.trim(),
          notify_email: address})});
      if (generation !== botGeneration || !dialog.open) return;
      $('ts-bot-name').value = $('ts-bot-webhook').value = $('ts-bot-email').value = '';
      note($('ts-bot-state'), `已添加。这里的 agent 可以向 #${made.number} 提问。`, 'ok');
      await loadBots();
      if (generation === botGeneration && dialog.open) {
        const opener = $('ts-bot-item-'+name);
        if (opener) {
          navigation.pop(false);
          $('ts-bot-filter').value = '';
          filterBots();
          openBot(opener);
          note($('ts-bot-state'), '已添加，请保存下方密钥。', 'ok');
        }
        showBotKey(made);
      }
    } catch (error) {
      note($('ts-bot-state'), '添加失败：' + error.message, 'bad');
    } finally {
      issuingKey = button.disabled = false;
    }
  }

  async function removeBot(name) {
    if (!confirm(`移除外部机器人 ${name}？它的凭证会立刻失效，信箱里未处理的请求也会删除。`)) return;
    try {
      await api('/api/ext-bots/' + encodeURIComponent(name), {method: 'DELETE'});
      if (activeBot === name) navigation.pop();
      note($('ts-bot-state'), '已移除 ' + name, 'ok');
      await loadBots();
    } catch (error) {
      note($('ts-bot-state'), '移除失败：' + error.message, 'bad');
    }
  }

  let pluginLoad = 0;
  async function loadPlugins() {
    const id = ++pluginLoad;
    const box = $('ts-plugins');
    if (!box) return;
    try {
      const data = await api('/api/plugins');
      if (id === pluginLoad) renderPlugins(data.plugins || []);
    } catch (error) {
      if (id !== pluginLoad) return;
      box.innerHTML = `<p class="ts-state bad">读取插件失败：${esc(error.message)}</p>`;
    }
  }

  async function togglePlugin(name, button) {
    const wanted = button.getAttribute('aria-checked') !== 'true';
    button.disabled = true;
    try {
      await api(`/api/plugins/${encodeURIComponent(name)}/${wanted ? 'enable' : 'disable'}`, { method: 'POST' });
      await loadPlugins();
      // let the sidebar redraw its plugin buttons without a page reload
      document.dispatchEvent(new CustomEvent('tmuxweb:plugins-changed'));
    } catch (error) {
      button.disabled = false;
      const row = button.closest('.ts-plugin');
      const note = row && row.querySelector('.ts-state');
      if (note) { note.textContent = error.message; note.className = 'ts-state bad'; }
      else if (row) row.insertAdjacentHTML('beforeend', `<p class="ts-state bad">${esc(error.message)}</p>`);
    }
  }

  async function loadDirectEntries() {
    // 换了网络（离开 tailnet / 隧道关了）时，浏览器里记住的直连源站会让"点下载没反应"，
    // 这里给一颗手动清除的按钮，不用等人跑去清 localStorage
    const forgetButton = $('ts-direct-forget');
    if (forgetButton) {
      forgetButton.onclick = () => {
        try { if (window.TmuxTransfer && TmuxTransfer.forget) TmuxTransfer.forget(); } catch {}
        try { localStorage.removeItem('tmuxweb.transfer.origin'); } catch {}
        note($('ts-direct-state'), '已清除，下次下载重新探测', 'ok');
      };
    }
    const list = $('ts-direct-list');
    const hint = $('ts-direct-hint');
    if (!list) return;
    list.innerHTML = '<p class="ts-hint">读取中…</p>';
    try {
      const data = await api('/api/system/addresses');
      const entries = (data.addresses || []).filter(item => item.kind !== 'public');
      if (!entries.length) {
        list.innerHTML = '<p class="ts-hint">这台机器没有可用的局域网 / Tailscale 地址。</p>';
        return;
      }
      const currentHost = data.host || location.host;
      list.innerHTML = entries.map(item => {
        const here = new URL(item.url).host === currentHost;
        return `<div class="ts-direct-row"><span class="ts-direct-kind">${esc(item.kind === 'tailnet' ? 'TS' : 'LAN')}</span>`
          + `<code>${esc(item.url)}</code>`
          + (here ? '<span class="ts-state ok">当前</span>' : '')
          + `<button class="ts-btn ts-copy" type="button" data-copy="${esc(item.url)}">复制</button></div>`;
      }).join('');
      const cf = (data.addresses || []).find(item => item.kind === 'public');
      hint.textContent = cf
        ? `当前页面走 ${cf.url}（Cloudflare）。下面这些地址不经 CF，局域网/tailnet 里用它们传文件最快。`
        : '局域网/Tailscale 直连地址：传输不经过 Cloudflare。';
    } catch (error) {
      list.innerHTML = `<p class="ts-state bad">读取失败：${esc(error.message)}</p>`;
    }
  }

  // ---- 子节点：本级签发的 auth key，以及接入的子节点 ----------------------
  const SCOPE_NAMES = { view: '只能看', input: '发按键', files: '文件读写', admin: '管理会话' };

  function fmtWhen(stamp) {
    if (stamp === null || stamp === undefined) return '永久';
    const when = new Date(stamp * 1000);
    const pad = number => String(number).padStart(2, '0');
    return `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}`
      + ` ${pad(when.getHours())}:${pad(when.getMinutes())}`;
  }

  // 勾选 = 权限：view 永远有，其余看勾没勾
  function policyScopes() {
    const scopes = ['view'];
    for (const name of ['input', 'files', 'admin']) {
      if (policyState[name]) scopes.push(name);
    }
    return scopes;
  }

  function paneList(text) {
    return (text || '').split(/[\s,，、]+/).filter(Boolean)
      .map(item => item.replace(/^[#%]/, '%'));
  }

  function scopeText(scopes) {
    return (scopes || []).map(scope => SCOPE_NAMES[scope] || scope).join(' + ');
  }

  // 正在编辑的那把 key（点「编辑」后原地展开表单）
  let editingKey = null;
  let policyState = { input: false, files: false, admin: false };

  const SCOPE_LABELS = { input: '发消息 / 按键', files: '文件读写', admin: '管理会话 + 终端' };

  function scopeChecksHtml(current) {
    const granted = new Set(current || ['view']);
    return Object.entries(SCOPE_LABELS).map(([scope, label]) => {
      const blocked = !policyState[scope];
      return `<label><input type="checkbox" data-key-scope="${scope}"`
        + `${granted.has(scope) ? ' checked' : ''}${blocked ? ' disabled' : ''}> ${label}`
        + `${blocked ? '（本机没开放）' : ''}</label>`;
    }).join('');
  }

  function keyEditorHtml(key) {
    const picked = key.panes !== 'all';
    const paneText = Array.isArray(key.panes) ? key.panes.join(', ') : '';
    return `<div class="ts-key"><div class="ts-key-main">`
      + `<div class="ts-key-name">编辑 ${esc(key.label || '未命名')}</div>`
      + `<div class="ts-scopes" id="ts-key-scopes">${scopeChecksHtml(key.scopes)}</div>`
      + `<label class="ts-field">有效期<select id="ts-key-ttl">`
      + '<option value="">保持不变（' + esc(fmtWhen(key.expires_at)) + '）</option>'
      + '<option value="3600">1 小时</option><option value="86400">1 天</option>'
      + '<option value="604800">7 天</option><option value="2592000">30 天</option>'
      + '<option value="0">永久</option></select></label>'
      + `<label class="ts-field">范围<select id="ts-key-range">`
      + `<option value="all"${picked ? '' : ' selected'}>全部窗格</option>`
      + `<option value="pick"${picked ? ' selected' : ''}>只给这几个</option></select></label>`
      + `<label class="ts-field" id="ts-key-picks"${picked ? '' : ' hidden'}>编号（逗号分隔）`
      + `<input id="ts-key-panes" value="${esc(paneText)}" autocomplete="off"></label>`
      + `<div class="ts-btns"><button class="ts-btn primary" type="button" data-save="${esc(key.id)}">保存</button>`
      + `<button class="ts-btn" type="button" data-cancel="1">取消</button></div>`
      + '</div></div>';
  }

  async function loadChildKeys() {
    const box = $('ts-child-keys');
    const counter = $('ts-child-count');
    try {
      const data = await api('/api/fed/tokens');
      const keys = data.tokens || [];
      counter.textContent = keys.filter(key => !key.revoked).length
        ? `${keys.filter(key => !key.revoked).length} 个有效` : '';
      box.innerHTML = keys.length ? keys.map(key => {
        if (editingKey === key.id) return keyEditorHtml(key);
        const range = key.panes === 'all' ? '全部窗格' : `指定 ${(key.panes || []).join(' ')}`;
        const when = key.revoked ? '已吊销' : `到期 ${fmtWhen(key.expires_at)}`;
        const actions = key.revoked
          ? `<button class="ts-btn danger" type="button" data-forget="${esc(key.id)}">删除</button>`
          : `<button class="ts-btn" type="button" data-edit="${esc(key.id)}">编辑</button>`
            + `<button class="ts-btn danger" type="button" data-revoke="${esc(key.id)}">吊销</button>`
            + `<button class="ts-btn danger" type="button" data-forget="${esc(key.id)}">删除</button>`;
        return '<div class="ts-key"><div class="ts-key-main">'
          + `<div class="ts-key-name">${esc(key.label || '未命名')}</div>`
          + `<div class="ts-key-meta">${esc(scopeText(key.scopes))} · ${esc(range)} · ${esc(when)}</div></div>`
          + `<div class="ts-key-actions">${actions}</div></div>`;
      }).join('') : '<p class="ts-hint">还没生成过 auth key。</p>';
    } catch (error) {
      counter.textContent = '';
      box.innerHTML = `<p class="ts-state bad">读取失败：${esc(error.message)}</p>`;
    }
  }

  async function saveKeyEdits(id) {
    const out = $('ts-child-state');
    const scopes = ['view', ...[...document.querySelectorAll('[data-key-scope]')]
      .filter(box => box.checked).map(box => box.dataset.keyScope)];
    const ttl = $('ts-key-ttl').value;
    const picked = $('ts-key-range').value === 'pick';
    const panes = picked ? paneList($('ts-key-panes').value) : 'all';
    if (picked && !panes.length) { note(out, '写一下要共享哪几个窗格', 'bad'); return; }
    const body = { scopes, panes };
    if (ttl !== '') body.ttl = Number(ttl);
    note(out, '正在保存…');
    try {
      await api(`/api/fed/tokens/${id}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      editingKey = null;
      note(out, '已更新（立即生效）', 'good');
      loadChildKeys();
    } catch (error) {
      note(out, error.message, 'bad');
    }
  }

  async function createChildKey() {
    const out = $('ts-child-state');
    const issued = $('ts-child-issued');
    const scopes = policyScopes();
    const ttl = Number($('ts-child-ttl').value);
    const picked = $('ts-child-range').value === 'pick';
    const panes = picked ? paneList($('ts-child-panes').value) : 'all';
    if (picked && !panes.length) { note(out, '写一下要共享哪几个窗格，比如 #12', 'bad'); return; }
    $('ts-child-create').disabled = true;
    note(out, '正在生成…');
    try {
      const made = await api('/api/fed/tokens', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: '控制台', scopes, panes, ttl }),
      });
      // 把"本机是怎么被访问到的"接在 key 后面，父节点只填名字 + 这一串就够
      const full = `${made.token}@${location.origin}`;
      issued.innerHTML = '<div class="ts-key"><div class="ts-key-main">'
        + '<div class="ts-key-name">新 auth key（只显示这一次）</div>'
        + `<div class="ts-key-meta">到期 ${esc(fmtWhen(made.expires_at))} · 复制到对方的「添加子节点」</div>`
        + `<div class="ts-key-value">${esc(full)}</div></div>`
        + `<button class="ts-btn" type="button" data-copy="${esc(full)}">复制</button></div>`;
      note(out, '已生成。关掉面板就看不到了，需要时重新生成或吊销。', 'good');
      loadChildKeys();
    } catch (error) {
      note(out, error.message, 'bad');
    } finally {
      $('ts-child-create').disabled = false;
    }
  }

  async function loadChildPolicy() {
    try {
      const data = await api('/api/fed/policy');
      policyState = data.allow;
      for (const box of document.querySelectorAll('[data-policy]')) {
        box.checked = !!data.allow[box.dataset.policy];
      }
    } catch (error) {
      note($('ts-child-policy-state'), `读取失败：${error.message}`, 'bad');
    }
  }

  async function saveChildPolicy() {
    const out = $('ts-child-policy-state');
    const flags = {};
    for (const box of document.querySelectorAll('[data-policy]')) flags[box.dataset.policy] = box.checked;
    note(out, '正在保存…');
    try {
      const data = await api('/api/fed/policy', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(flags),
      });
      // 记住新政策：紧接着「生成 auth key」就是按这三个勾给权限的
      policyState = data.allow;
      note(out, '已保存（立刻生效，已签出的 key 也受这个限制）', 'good');
    } catch (error) {
      note(out, error.message, 'bad');
      loadChildPolicy();
    }
  }

  async function open() {
    if (!dialog || dialog.open) return;
    selectTab('export');
    $('ts-form').reset();
    for (const id of ['ts-pw-state', 'ts-export-state', 'ts-import-state']) note($(id), '');
    $('ts-import-name').textContent = '未选择文件';
    $('ts-import-name').classList.remove('picked');
    $('ts-pw-source').textContent = '读取中…';
    navigation.reset();
    dialog.showModal();
    renderThemes();
    const prefs = api('/api/prefs');
    prefs.then(data=>window.TmuxExtensions?.update(data.extensions)).catch(()=>{});
    loadSidebarPref(prefs);
    loadPreviewPref(prefs);
    loadInterfaceDefaults(prefs);
    loadPlugins();
    $('ts-bot-filter').value = '';
    loadBots();
    loadTransferPref(prefs);
    // Chrome/Firefox auto-focus the first control, Safari draws its blue ring on it: park the focus on
    // the dialog instead, so opening 设置 never comes with a highlighted row
    for (const element of dialog.querySelectorAll('.ts-row, .ts-btn, a, button, input')) {
      if (document.activeElement === element) element.blur();
    }
    dialog.tabIndex = -1;
    dialog.focus({ preventScroll: true });
    try {
      const info = await api('/api/settings');
      $('ts-version').textContent = info.release ? 'TmuxWeb v' + info.release : '';
      $('ts-pw-source').textContent = info.password_source === 'file'
        ? '已自定义（哈希保存在 passwords.json，可用这里再次修改）'
        : '环境变量 TMUX_WEB_PASSWORD（改一次后即保存到 passwords.json）';
    } catch (error) {
      $('ts-pw-source').textContent = `读取失败：${error.message}`;
    }
  }

  function mount() {
    if (mounted) return true;
    const buttons = [...document.querySelectorAll('#settings-open, [data-settings-open]')];
    if (!buttons.length) return false;

    if (!document.getElementById('ts-style')) {
      const style = document.createElement('style');
      style.id = 'ts-style';
      style.textContent = STYLE;
      document.head.appendChild(style);
    }
    if (!document.getElementById('ts-dialog')) {
      const shell = document.createElement('dialog');
      shell.id = 'ts-dialog';
      shell.className = 'ts-dialog';
      shell.setAttribute('aria-labelledby', 'ts-title');
      shell.innerHTML = MARKUP;
      document.body.appendChild(shell);
    }
    dialog = $('ts-dialog');
    const harness = $('harness-panel');
    let maintenance;
    async function mountMaintenance() {
      if (!harness.open || !dialog.open) return;
      try {
        const module = await import('/assets/harness-maintenance.js');
        maintenance ||= module.mountHarnessMaintenance(api);
        const hosts = window.TmuxSidebar?.hosts ?? (await api('/api/hosts')).hosts;
        if (harness.open && dialog.open) maintenance.setHosts(window.TmuxSidebar?.hosts ?? hosts);
      } catch (error) {
        $('harness-status').textContent = '读取失败：'+error.message;
      }
    }
    $('harness-refresh').addEventListener('click', () => {
      if (!$('harness-host').options.length) mountMaintenance();
    });
    harness.addEventListener('toggle', () => harness.open ? mountMaintenance() : maintenance?.pause());
    dialog.addEventListener('close', () => {
      harness.open = false;
      maintenance?.pause();
    });
    window.addEventListener('tmuxweb:sidebar-hosts', () => {
      if (!dialog.open) return;
      const hosts = window.TmuxSidebar.hosts;
      if (harness.open) maintenance?.setHosts(hosts);
      for (const panel of dialog.querySelectorAll('.ts-relay:not([hidden])')) {
        if (!panel.dataset.busy && hosts?.length) routeChoices(panel,hosts);
      }
    });
    navigation = mountNavigation();
    for (const button of dialog.querySelectorAll('[data-ts-tab]')) {
      button.onclick = () => selectTab(button.dataset.tsTab);
    }
    for (const button of buttons) button.onclick = () => open();
    $('ts-close').onclick = () => dialog.close();
    dialog.addEventListener('click', event => {
      const button = event.target.closest('[data-copy]');
      if (!button) return;
      event.preventDefault();
      const text = button.dataset.copy;
      const done = () => { button.textContent = '已复制'; setTimeout(() => { button.textContent = '复制'; }, 1200); };
      const legacyCopy = () => {
        const area = document.createElement('textarea');
        area.value = text; document.body.appendChild(area); area.select();
        try { document.execCommand('copy'); done(); } catch (error) { /* ignore */ }
        area.remove();
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(legacyCopy);
      } else {
        legacyCopy();
      }
    });
    $('ts-child-range').addEventListener('change', event => {
      $('ts-child-picks').hidden = event.target.value !== 'pick';
    });
    $('ts-child-create').addEventListener('click', () => createChildKey());
    for (const box of document.querySelectorAll('[data-policy]')) {
      box.addEventListener('change', () => saveChildPolicy());
    }
    $('ts-child-keys').addEventListener('click', async event => {
      const out = $('ts-child-state');
      const edit = event.target.closest('[data-edit]');
      if (edit) {
        editingKey = edit.dataset.edit;
        loadChildKeys();
        return;
      }
      const cancel = event.target.closest('[data-cancel]');
      if (cancel) {
        editingKey = null;
        loadChildKeys();
        return;
      }
      const save = event.target.closest('[data-save]');
      if (save) { saveKeyEdits(save.dataset.save); return; }
      const revoke = event.target.closest('[data-revoke]');
      if (revoke) {
        revoke.disabled = true;
        try {
          await api(`/api/fed/tokens/${revoke.dataset.revoke}`, { method: 'DELETE' });
          note(out, '已吊销，那台控制台下次请求就会被拒', 'good');
          loadChildKeys();
        } catch (error) {
          revoke.disabled = false;
          note(out, error.message, 'bad');
        }
        return;
      }
      const forget = event.target.closest('[data-forget]');
      if (forget) {
        if (!confirm('删除这条 auth key 记录？（对方会立刻失效，记录也不再显示）')) return;
        forget.disabled = true;
        try {
          await api(`/api/fed/tokens/${forget.dataset.forget}?purge=1`, { method: 'DELETE' });
          note(out, '已删除', 'good');
          loadChildKeys();
        } catch (error) {
          forget.disabled = false;
          note(out, error.message, 'bad');
        }
      }
    });
    $('ts-child-keys').addEventListener('change', event => {
      if (event.target.id === 'ts-key-range') {
        $('ts-key-picks').hidden = event.target.value !== 'pick';
      }
    });
    $('ts-transfer-direct').addEventListener('click', () => toggleTransferDirect());
    $('ts-sidebar-memory').addEventListener('click', () => toggleSidebarMemory());
    $('ts-preview-delay').addEventListener('change', event => savePreviewDelay(event.target.value));
    // interface rows bind their own change handler on paint (dynamic catalog)
  window.addEventListener('storage', event => {
    if (event.key !== 'tmux-manual-inspect') return;
    inspectWrites++;
    paintManualInspect(event.newValue === 'on');
  });
  loadExperimentalPrefs();
  $('ts-tunnel-start').addEventListener('click', () => toggleTunnel(true));
  $('ts-tunnel-stop').addEventListener('click', () => toggleTunnel(false));
  $('ts-tunnel-toggle').addEventListener('click', () => loadTunnel());
    document.addEventListener('tmuxweb:extensions',renderThemes);
    $('ts-themes').addEventListener('click', event => {
      const button = event.target.closest('[data-theme]');
      if (button) chooseTheme(button.dataset.theme);
    });
    $('ts-layout').addEventListener('change', event => window.TmuxTheme?.setLayout?.(event.target.value));
    document.addEventListener('tmuxweb:layout', event => renderLayout(event.detail));
    $('ts-bot-new').onclick = event => openBot(event.currentTarget);
    $('ts-bot-filter').oninput = filterBots;
    $('ts-bot-list').onclick = event => {
      const item = event.target.closest('[data-open-bot]');
      if (item) openBot(item);
    };
    $('ts-new-mail-toggle').onclick = () => {
      newBotMail($('ts-bot-email').disabled);
      note($('ts-bot-state'),'');
    };
    $('ts-bot-email').oninput=event=>{
      if(MAIL_SHAPE.test(event.target.value.trim())){
        event.target.setAttribute('aria-invalid','false');
        note($('ts-bot-state'),'');
      }
    };
    $('ts-bot-add').addEventListener('click', addBot);
    $('ts-mail-save').addEventListener('click', saveMail);
    $('ts-bots').addEventListener('input', event => {
      if(event.target.id==='ts-bot-alias'){
        const bot=bots.get(activeBot);
        $('ts-bot-rename').disabled=!bot||botAlias(event.target,bot)===(bot.display_name||'');
      }
      if (event.target.matches('[data-bot-email]')) checkBotEmail(event.target);
      if (event.target.matches('[data-route-number]')) filterRoutes(event.target.closest('.ts-relay'));
      if (event.target.matches('[data-target]')) {
        const panel = event.target.closest('.ts-relay');
        showPicked(panel);
        if (event.target.checked) continuePicking(panel, false);
      }
    });
    $('ts-bots').addEventListener('keydown', event => {
      if(event.key==='Escape'&&event.target.closest('#ts-bot-editor')){
        if(event.isComposing||event.keyCode===229)return;
        event.preventDefault();
        event.stopPropagation();
        if(!$('ts-bot-alias').disabled)editBotName(false);
        return;
      }
      if(event.key==='Enter'&&event.target.id==='ts-bot-alias'){
        if(event.isComposing||event.keyCode===229)return;
        event.preventDefault();
        renameExternalBot();
        return;
      }
      if (event.key==='Enter' && !event.isComposing && event.target.matches('[data-route-number]')) {
        event.preventDefault();
        const panel = event.target.closest('.ts-relay');
        const query = event.target.value.trim();
        const visible = [...panel.querySelectorAll('label:not([hidden]) > [data-target]:enabled')];
        const exact = visible.find(box=>box.value==='#'+query.replace(/^#/, ''));
        const box = /^#?\d+$/.test(query) ? exact : visible.length===1 && visible[0];
        if (query && box) {
          box.checked=true;
          showPicked(panel);
          continuePicking(panel, true);
        }
      }
      if (event.key === 'Enter' && event.target.matches('[data-bot-email]')) { event.preventDefault(); setBotEmail(event.target); }
    });
    $('ts-bots').addEventListener('click', event => {
      const noticeSwitch=event.target.closest('#ts-notice-toggle');
      if(noticeSwitch)return toggleBotMail(noticeSwitch);
      if(event.target.closest('#ts-bot-edit'))return editBotName(true);
      if(event.target.closest('#ts-bot-cancel-edit'))return editBotName(false);
      if(event.target.closest('#ts-bot-rename'))return renameExternalBot();
      const activity = event.target.closest('#ts-open-bot-activity');
      if (activity) {
        const name = activeBot;
        return navigation.openView(activity, '交互记录与任务 · '+name, async root => {
          root.textContent = '读取中…';
          try {
            const module = await import('/assets/bot-activity.js');
            if (root.isConnected) module.mount(root, name, api);
          } catch (error) { root.textContent = '加载失败 · '+error.message; }
        });
      }
      const guide = event.target.closest('#ts-open-bot-guide');
      if (guide) return openBotGuide(guide);
      const slack = event.target.closest('[data-open-slack]');
      if (slack) return openSlack(slack);
      const relay = event.target.closest('[data-open-relay]');
      if (relay) return openBotRelay(relay);
      const more = event.target.closest('[data-route-more]');
      if (more) return continuePicking(more.closest('.ts-relay'), true);
      const remove = event.target.closest('[data-unpick]');
      if (remove) {
        const panel = remove.closest('.ts-relay');
        panel.querySelector(`[data-target][value="${remove.dataset.unpick}"]`).checked=false;
        showPicked(panel);
        panel.querySelector('[data-route-more]').focus();
        return;
      }
      const access = event.target.closest('[data-route-add],[data-revoke]');
      if(access) return botRoutes(access.closest('.ts-relay'), true, access.dataset.revoke);
      const rotate = event.target.closest('[data-bot-rotate]');
      if (rotate) return rotateBotKey(rotate);
      const button = event.target.closest('[data-bot-remove]');
      if (button) removeBot(button.dataset.botRemove);
      const save = event.target.closest('[data-bot-email-save]');
      if (save) setBotEmail(save.closest('[data-bot]').querySelector('[data-bot-email]'));
      const again = event.target.closest('[data-bot-again]');
      if (again) resendBotNotice(again.dataset.botAgain, again);
      const test = event.target.closest('[data-bot-test]');
      if (test) testBotNotice(test.dataset.botTest, test);
    });
    dialog.addEventListener('close', clearBotKey);
    window.addEventListener('pagehide', clearBotKey);
    $('ts-bot-key-done').onclick = clearBotKey;
    const keys = $('ts-bots-panel');
    if ('CommandEvent' in window) {
      keys.addEventListener('command', event => {
        if (event.command === '--copy-bot') copyBotField(event.target);
      }, true);
    } else {
      keys.addEventListener('click', event => {
        const button = event.target.closest('[command="--copy-bot"]');
        if (button) copyBotField($(button.getAttribute('commandfor')));
      });
    }
    $('ts-extensions').onclick=event=>navigation.openView(event.currentTarget,'扩展中心',extensionsView);
    document.addEventListener('tmuxweb:extensions',()=>{if(dialog.open)renderThemes();});
    $('ts-plugins').addEventListener('click', event => {
      const config = event.target.closest('[data-configure]');
      if(config)return openPluginSettings(config);
      const button = event.target.closest('[data-toggle]');
      if (button) togglePlugin(button.dataset.toggle, button);
    });
    $('ts-logout').onclick = async () => {
      try { await fetch('/logout', { method: 'POST' }); } catch { /* the redirect decides */ }
      // Signing out also drops what this browser saved to open quickly: the stored page and the last chats.
      try { navigator.serviceWorker?.controller?.postMessage('forget-pages'); } catch { /* no worker */ }
      try { window.TmuxPaneCache?.clear(); } catch { /* storage unavailable */ }
      location.href = '/login';
    };
    for (const button of dialog.querySelectorAll('[data-ts-export]')) {
      button.onclick = () => exportConfig(button.dataset.tsExport);
    }
    $('ts-import-pick').onclick = () => $('ts-import-file').click();
    $('ts-import-file').onchange = () => {
      const file = $('ts-import-file').files[0];
      $('ts-import-name').textContent = file
        ? `${file.name}（${file.size < 1024 ? `${file.size} B` : `${(file.size / 1024).toFixed(1)} KB`}）`
        : '未选择文件';
      $('ts-import-name').classList.toggle('picked', !!file);
    };
    $('ts-import-run').onclick = () => importConfig();
    $('ts-form').addEventListener('submit', async event => {
      event.preventDefault();
      if ($('ts-pw-panel').hidden) return;
      for (const input of $('ts-pw-panel').querySelectorAll('input')) {
        if (!input.reportValidity()) return;
      }
      const out = $('ts-pw-state');
      const current = $('ts-pw-current').value;
      const next = $('ts-pw-new').value;
      const again = $('ts-pw-confirm').value;
      if (next !== again) { note(out, '两次输入的新密码不一致', 'bad'); return; }
      $('ts-pw-submit').disabled = true;
      note(out, '正在修改…');
      try {
        await api('/api/settings/password', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ current, next }),
        });
        note(out, '密码已更新，其他设备需要重新登录；这个浏览器保持登录', 'good');
        $('ts-pw-current').value = '';
        $('ts-pw-new').value = '';
        $('ts-pw-confirm').value = '';
        $('ts-pw-source').textContent = '已自定义（哈希保存在 passwords.json，可用这里再次修改）';
      } catch (error) {
        note(out, error.message, 'bad');
      } finally {
        $('ts-pw-submit').disabled = false;
      }
    });

    mounted = true;
    // The share owner performs password verification in a top-level context.
    // Restore only the local import view, never a URL supplied by the owner.
    try {
      const key = 'tmuxweb.settings-import';
      const result = JSON.parse(sessionStorage.getItem(key) || 'null');
      if (result?.path === location.pathname) {
        sessionStorage.removeItem(key);
        open();
        $('ts-direct-toggle').click();
        dialog.querySelector('[data-manager="imported"]').click();
        const frame = dialog.querySelector('iframe');
        frame.addEventListener('load', () => {
          const out = frame.contentDocument?.getElementById('import-chat-status');
          if (out) out.textContent = result.message;
        }, {once:true});
      }
    } catch { /* Storage may be unavailable in private browsing. */ }
    return true;
  }

  window.TmuxSettings = { mount, open };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => mount(), { once: true });
  } else {
    mount();
  }
})();
