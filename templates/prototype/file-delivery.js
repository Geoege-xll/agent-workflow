/* 唯一delivery模板的文件编排器：只消费公开目录，不构建控制连接、不猜测服务端口。 */
(async () => {
  "use strict";
  if (location.protocol !== "file:" || parent !== window) return;
  const $ = (id) => document.getElementById(id), state = window.XYFileDeliveryEntry?.state;
  const announce = (message) => { $("review-status").textContent = message; };
  const fail = (message) => { $("prototype-empty").hidden = false; $("prototype-empty").textContent = message; announce(message); };
  let catalog = state?.catalog;
  let directoryTrusted = false;
  const secureHandshake = typeof globalThis.crypto?.getRandomValues === "function";
  const recovery = "交付目录未通过位置校验，请让Agent在当前目录重新执行prepare-delivery；当前画稿保留，目录与评审绑定已停用。";
  const filename = /^[a-z0-9][a-z0-9-]*\.html$/;
  const invalid = (catalog) => !catalog || catalog.schema_version !== 1 || !Array.isArray(catalog.pages) || !catalog.pages.length || catalog.pages.length > 256
    || !catalog.pages.every((entry) => filename.test(entry.name) && entry.name !== "index.html" && typeof entry.path === "string" && !entry.path.split("/").some((part) => part === ".." || !part) && entry.path.split("/").pop() === entry.name && typeof entry.label === "string" && entry.label.length <= 1024
      && Array.isArray(entry.groups) && entry.groups.length <= 32 && entry.groups.every((group) => typeof group?.label === "string" && group.label.trim() && group.label.length <= 1024 && typeof group.open === "boolean"))
    || new Set(catalog.pages.map((entry) => entry.name)).size !== catalog.pages.length;
  if (invalid(catalog)) { fail("交付目录无效，请重新准备交付入口。"); return; }
  // 摘要仅绑定当前文件所在目录，无机器绝对路径进入发现信息；不以旧软链推断新目录身份。
  // crypto缺失或失败必须关闭目录/评审能力，不能把可见原稿误称为旧项目的可信交付。
  try {
    if (!secureHandshake || typeof state.originalFileURL !== "string" || !/^[a-f0-9]{64}$/.test(catalog.directory_sha256 || "") || !globalThis.crypto?.subtle) throw Error("directory_unverified");
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(new URL(".", state.originalFileURL).href));
    directoryTrusted = Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("") === catalog.directory_sha256;
  } catch { directoryTrusted = false; }
  // A copied viewer has only the local page list. Never probe the old host on a move.
  const portable = state.portable && catalog.portable === true;
  async function localEntry() {
    state.catalog = null;
    const live = await new Promise((resolve) => {
      const script = document.createElement("script");
      script.src = new URL("../.xy-prototype-entry/catalog.js", state.mount).href;
      script.onload = () => { script.remove(); resolve(state.catalog); };
      script.onerror = () => { script.remove(); resolve(null); };
      document.head.append(script);
    });
    if (live?.directory_sha256 !== catalog.directory_sha256 || invalid(live) || live.portable) return null;
    const page = catalog.pages.find((item) => item.name === state.name);
    return live.pages.find((item) => item.path === page?.path && item.plan_source === page.plan_source);
  }
  if (portable && directoryTrusted) {
    const local = await localEntry();
    if (local) catalog.pages.find((item) => item.name === state.name).binding = local.binding;
    else directoryTrusted = false;
  }
  if (!directoryTrusted && !portable) catalog = { pages: [{ name: state.name, path: state.name, label: state.name, viewport: null, binding: null }] };
  const offline = portable && !directoryTrusted;
  $("open-review").hidden = !directoryTrusted;
  const initial = catalog.pages.find((entry) => entry.name === state.name); if (!initial) { fail("此页面未登记，请重新准备交付入口。"); return; }
  const preview = $("prototype-preview"), viewport = $("canvas-viewport");
  // 只有file设计子页允许same-origin以加载相对资源；HTTP评审仍由原承载器严格allow-scripts。
  preview.setAttribute("sandbox", "allow-scripts allow-same-origin");
  let current = null, nonce = "", readyTimer, cameraValue = null, closed = false;
  const presentation = window.PrototypeCanvasPresentation.create({ viewport, world: $("canvas-world"), preview,
    toolbar: $("canvas-floating-controls"), entry: initial, onResize: () => camera.refresh() });
  const camera = window.PrototypeReviewCamera.create({ viewport, world: $("canvas-world"), read: () => cameraValue,
    write: (value) => { cameraValue = value; }, dimensions: presentation.read, readArea: presentation.readArea,
    onApply: (value) => { $("canvas-zoom-reset").textContent = `${Math.max(1, Math.round(value.k * 100))}%`; } });
  function reviewURL(entry) {
    if (!directoryTrusted) return null;
    const binding = entry.binding;
    if (!binding || !/^[a-f0-9]{32,128}$/.test(binding.review_id || "") || !/^[a-f0-9]{16,128}$/.test(binding.instance || "")
      || typeof binding.request_id !== "string" || !/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(binding.origin || "")) return null;
    if (Number(binding.origin.split(":").pop()) > 65535) return null;
    const origin = new URL(binding.origin);
    return `${origin.origin}/_entry-review/${encodeURIComponent(binding.instance)}/${encodeURIComponent(binding.review_id)}/${encodeURIComponent(entry.name)}`;
  }
  function updateReview(entry) {
    const review = reviewURL(entry);
    $("review-help").hidden = !review;
    if (directoryTrusted) {
      $("open-review").href = review || "#review-recovery";
      $("open-review").textContent = review ? "进入评审 ↗" : "恢复评审";
    }
  }
  function announceReview() {
    if (offline) announce("离线浏览 · 可切换页面、操作原型和查看开发说明");
    else if (!directoryTrusted) announce(recovery);
    else announce(reviewURL(current) ? "本页已登记评审入口，连接未核验。如无法打开，请选择「恢复评审」。" : "本页尚未连接评审服务，可选择「恢复评审」。");
  }
  function navigate(entry, target) {
    if (target) {
      const destination = new URL(entry.name, state.originalFileURL);
      destination.search = target.search; destination.hash = target.hash;
      if (destination.href !== location.href) location.assign(destination.href);
      return;
    }
    // 重选当前页时只收起目录。仅更新 iframe 片段不会重启子页，换 nonce 会让现有握手失效。
    if (current?.name === entry.name) return;
    // file文档是opaque origin，History API不能把当前地址改成另一个文件。
    // 登记页切换使用正常顶层file导航，刷新/新标签评审始终对应当前具体物理HTML。
    if (entry.name !== state.name) { location.assign(new URL(entry.name, state.originalFileURL).href); return; }
    current = entry; clearTimeout(readyTimer); nonce = secureHandshake ? Array.from(globalThis.crypto.getRandomValues(new Uint8Array(24)), (value) => value.toString(16).padStart(2, "0")).join("") : "";
    presentation.select(entry); cameraValue = null;
    $("current-page-title").textContent = entry.label; document.title = `${entry.label} · 原型交付`; preview.title = entry.label;
    $("page-contract-content").replaceChildren(); $("prototype-empty").hidden = true; preview.hidden = false; preview.setAttribute("aria-busy", "true");
    const original = new URL(state.originalFileURL || location.href);
    const route = (original.search || original.hash)
      ? window.PrototypeCanvasHost.businessTarget(catalog.pages, entry, entry.name + original.search + original.hash) : null;
    const url = new URL(entry.name, location.href);
    url.search = route?.search || ""; url.hash = route?.hash || "";
    if (!secureHandshake) {
      // 整个crypto缺失时不能建立安全随机握手，也不能用弱随机冒充可信连接。
      // 直接显示当前物理原稿并保留其原生滚动/业务行为；不发送握手、不等待ready，
      // 不启用旧目录、评审或依赖子页消息的开发说明。此退化只承诺原稿可读。
      camera.fit(); preview.src = url.href;
      preview.setAttribute("aria-busy", "false");
      $("open-developer").disabled = true; $("navigation-toggle").disabled = true;
      $("open-review").removeAttribute("href"); $("open-review").setAttribute("aria-disabled", "true");
      announce(`${recovery} 安全随机能力不可用，当前仅显示原稿。`); return;
    }
    const handshake = new URLSearchParams({ "xy-file-nonce": nonce, "xy-file-page": entry.name });
    if (url.hash) handshake.set("xy-file-fragment", url.hash);
    url.hash = handshake;
    updateReview(entry);
    // 标题和评审入口都已完成布局后再取首次适应尺寸，离线入口也采用同一相机。
    camera.fit(); preview.src = url.href;
    selectNavigation(entry.name);
    announce("正在载入当前原稿……"); readyTimer = setTimeout(() => fail("设计页通信超时，请重新准备交付入口后打开；原稿保持。"), 7000);
  }
  preview.addEventListener("load", () => { if (!closed && secureHandshake) preview.contentWindow.postMessage({ type: "xy-file:connect", page: current.name, nonce }, "*"); });
  window.addEventListener("hashchange", () => {
    if (closed || !secureHandshake || !current) return;
    const target = window.PrototypeCanvasHost.businessTarget(catalog.pages, current, current.name + location.hash);
    if (target) preview.contentWindow.postMessage({ type: "xy-file:fragment", page: current.name, nonce, hash: target.hash }, "*");
  });
  window.addEventListener("message", (event) => { const data = event.data;
    if (closed || !secureHandshake || event.source !== preview.contentWindow || event.origin !== "null" || !data || data.page !== current.name || data.nonce !== nonce) return;
    if (data.type === "xy-file:ready") { clearTimeout(readyTimer); presentation.matchColorScheme(data.colorScheme); preview.setAttribute("aria-busy", "false"); announceReview(); }
    if (data.type === "xy-file:size" && presentation.resize(data, true)) camera.refresh();
    if (data.type === "xy-file:contract") {
      // 文件路径只从位置校验通过的登记生成，并按路径段编码；跨目录链接不能由子页消息指定。
      const parts = current.plan_source?.split("/");
      const safe = directoryTrusted && parts?.every((part) => part && part !== "." && part !== ".." && !part.includes("\\")) && current.plan_source.endsWith(".md");
      const path = safe ? "../".repeat(current.path.split("/").length - 1) + parts.map(encodeURIComponent).join("/") : null;
      window.PrototypeCanvasPresentation.contract(data.sections, data.fragment, path && new URL(path, state.originalFileURL).href);
    }
    if (data.type === "xy-file:navigate") {
      const target = (directoryTrusted || portable) && window.PrototypeCanvasHost.businessTarget(catalog.pages, current, data.target);
      if (target) navigate(target.entry, target); else announce("目标未登记，当前原稿保持。");
    }
    if (data.type === "xy-file:gesture" && cameraValue) { if (data.gesture === "pan" && [data.dx, data.dy].every(Number.isFinite) && Math.abs(data.dx) < 10000 && Math.abs(data.dy) < 10000) camera.move(data.dx * cameraValue.k, data.dy * cameraValue.k);
      if (data.gesture === "zoom" && [data.factor, data.x, data.y].every(Number.isFinite) && data.factor >= .01 && data.factor <= 100) camera.zoom(data.factor, cameraValue.x + data.x * cameraValue.k, cameraValue.y + data.y * cameraValue.k); }
  });
  const selectNavigation = window.PrototypeCanvasPresentation.navigation(catalog.pages,
    (entry) => new URL(entry.name, state.originalFileURL).href, (entry) => { closeNavigation(); navigate(entry); });
  const toggle = $("navigation-toggle"), navigation = $("delivery-navigation");
  toggle.addEventListener("click", () => { navigation.hidden = !navigation.hidden; toggle.setAttribute("aria-expanded", String(!navigation.hidden)); });
  // 目录选择和 Esc 共用同一收起路径；只恢复工具按钮焦点，不干预 iframe 业务事件。
  function closeNavigation() { navigation.hidden = true; toggle.setAttribute("aria-expanded", "false"); toggle.focus(); }
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !navigation.hidden) { event.preventDefault(); closeNavigation(); } });
  $("open-developer").addEventListener("click", () => { $("developer-dialog").showModal(); $("developer-title").focus(); });
  $("developer-close").addEventListener("click", () => $("developer-dialog").close());
  function showRecovery(event) {
    event.preventDefault();
    if (!directoryTrusted) return;
    const request = current.binding?.request_id;
    $("recovery-request").value = `请在本项目恢复 ${current.path} 的原型评审${request ? "（原请求 " + request + "）" : ""}。核对原需求 ${current.plan_source || ""} 和已批准的页面范围，同步画布并重开本轮评审，保留已有反馈。`;
    $("copy-recovery").textContent = "复制请求";
    $("review-recovery").showModal();
  }
  $("open-review").addEventListener("click", (event) => { if (!reviewURL(current)) showRecovery(event); });
  $("review-help").addEventListener("click", showRecovery);
  $("recovery-close").addEventListener("click", () => $("review-recovery").close());
  $("reload-delivery").addEventListener("click", () => location.reload());
  $("copy-recovery").addEventListener("click", async () => {
    const field = $("recovery-request");
    try {
      await navigator.clipboard.writeText(field.value);
      $("copy-recovery").textContent = "已复制";
    } catch {
      field.focus(); field.select(); $("copy-recovery").textContent = "请手动复制选中文字";
    }
  });
  $("canvas-fit").addEventListener("click", camera.fit); $("canvas-zoom-out").addEventListener("click", () => camera.zoom(1 / 1.25));
  $("canvas-zoom-in").addEventListener("click", () => camera.zoom(1.25)); $("canvas-zoom-reset").addEventListener("click", camera.resetZoom);
  window.addEventListener("pagehide", () => { closed = true; clearTimeout(readyTimer); presentation.close(); camera.close(); });
  navigate(initial);
  // Returning from the agent may follow a stop or a restart. Read only the local
  // catalog on focus, never contact an HTTP service in the background.
  if (portable && directoryTrusted) window.addEventListener("focus", async () => {
    const local = await localEntry();
    if (closed) return;
    current.binding = local?.binding || null;
    updateReview(current);
    if (preview.getAttribute("aria-busy") === "false") announceReview();
  });
})();
