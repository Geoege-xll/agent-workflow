/* Minimal MCP Apps view transport. The parent sandbox owns the MCP session. */
(() => {
  "use strict";
  const PROTOCOL_VERSION = "2026-01-26";
  const REOPEN = "请在宿主中重新打开模型设置。";
  const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const own = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
  const failure = (code, message) => Object.assign(new Error(message), {code});

  class McpConnection {
    constructor(view, timeout = 45000) {
      this.view = view;
      this.parent = view.parent;
      this.timeout = timeout;
      this.pending = new Map();
      this.nextId = 0;
      this.origin = null;
      this.ready = false;
      this.receive = this.receive.bind(this);
    }
    async start() {
      if (this.ready) return;
      if (!this.parent || this.parent === this.view) throw failure("host_unavailable", "此设置页需要宿主的 MCP Apps 支持。" + REOPEN);
      this.view.addEventListener("message", this.receive);
      try {
        const result = await this.request("ui/initialize", {
          protocolVersion:PROTOCOL_VERSION, appCapabilities:{}, appInfo:{name:"Native Agent Config", version:this.view.document.body.dataset.appVersion}
        }, undefined, Math.min(this.timeout, 8000));
        if (result?.protocolVersion !== PROTOCOL_VERSION || !object(result.hostCapabilities) || !object(result.hostInfo)) {
          throw failure("host_unavailable", "宿主的 MCP Apps 协议响应无效。" + REOPEN);
        }
        this.ready = true;
        this.send({method:"ui/notifications/initialized"});
      } catch (error) { this.close(); throw error; }
    }
    send(message) {
      // Initialization discovers the immediate sandbox parent with no configuration
      // data. Afterward pin its origin where serializable, and always check its WindowProxy.
      const targetOrigin = this.origin && this.origin !== "null" ? this.origin : "*";
      this.parent.postMessage({jsonrpc:"2.0", ...message}, targetOrigin);
    }
    receive(event) {
      const message = event.data;
      if (event.source !== this.parent || (this.origin !== null && event.origin !== this.origin) ||
          !object(message) || message.jsonrpc !== "2.0") return;
      if (typeof message.method === "string") {
        if (!this.ready || !["string", "number"].includes(typeof message.id)) return;
        if (["ping", "ui/resource-teardown"].includes(message.method)) {
          this.send({id:message.id, result:{}});
          if (message.method === "ui/resource-teardown") { this.close(); this.onDisconnect?.(); }
        } else this.send({id:message.id, error:{code:-32601, message:"Method not found"}});
        return;
      }
      const request = this.pending.get(message.id);
      if (!request || own(message, "result") === own(message, "error")) return;
      if (this.origin === null) this.origin = event.origin;
      if (own(message, "error")) request.finish(failure("request_failed", "宿主未能完成配置请求。"));
      else request.finish(null, message.result);
    }
    request(method, params, signal, timeout = this.timeout) {
      const cancelled = () => failure("cancelled", "请求已取消。");
      if (signal?.aborted) return Promise.reject(cancelled());
      const id = ++this.nextId;
      return new Promise((resolve, reject) => {
        const finish = (error, result) => {
          this.pending.delete(id);
          clearTimeout(timer);
          signal?.removeEventListener("abort", cancel);
          if (error) reject(error);
          else resolve(result);
        };
        const cancel = () => finish(cancelled());
        const timer = setTimeout(() => finish(failure("timeout", "宿主未及时响应。草稿已保留。")), timeout);
        this.pending.set(id, {finish});
        signal?.addEventListener("abort", cancel, {once:true});
        try { this.send({id, method, params}); }
        catch (_) { finish(failure("host_unavailable", "无法连接宿主配置服务。" + REOPEN)); }
      });
    }
    call(name, args, signal) {
      if (!this.ready) return Promise.reject(failure("host_unavailable", "配置连接已关闭。" + REOPEN));
      return this.request("tools/call", {name, arguments:args}, signal);
    }
    resize(height) {
      if (this.ready) this.send({method:"ui/notifications/size-changed", params:{height}});
    }
    close() {
      this.ready = false;
      this.origin = null;
      this.view.removeEventListener("message", this.receive);
      for (const request of this.pending.values()) request.finish(failure("host_unavailable", "配置连接已关闭。" + REOPEN));
    }
  }

  if (typeof module !== "undefined" && module.exports) module.exports = {McpConnection};
  else globalThis.ConsoleMcpConnection = {McpConnection, REOPEN};
})();
