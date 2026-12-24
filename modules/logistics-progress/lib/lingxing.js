'use strict';

const { CODE_RE } = require('./parse');

class LingxingError extends Error {}

function numberOr(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

class Lingxing {
  constructor({ key, days = 180 } = {}) {
    this.key = key || process.env.LINGXING_MCP_KEY || '';
    this.url = 'https://openmcp.lingxing.com/mcp-servers/lingxing-mcp';
    this.sid = null;
    this.n = 0;
    this.days = days;
    this.last = 0;
    this._rows = null;
    this._details = {};
    this.NOTE_KEYS = ['remark', 'remarks', 'order_remark', 'remark_text', 'note', 'memo'];
    this.LIST = 'overseas_inbound_list';
    this.DETAIL = 'overseas_stock_order_detail';
  }

  async _post(body) {
    const headers = {
      'Content-Type': 'application/json',
      Accept: 'application/json, text/event-stream',
      'X-Mcp-Key': this.key,
    };
    if (this.sid) headers['Mcp-Session-Id'] = this.sid;
    const r = await fetch(this.url, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(120000),
    });
    const sid = r.headers.get('Mcp-Session-Id');
    if (sid) this.sid = sid;
    return await r.text();
  }

  async _rpc(method, params) {
    this.n += 1;
    const body = { jsonrpc: '2.0', id: this.n, method };
    if (params !== undefined) body.params = params;
    let b = await this._post(body);
    const trim = b.trim();
    if (trim.startsWith('event:') || trim.startsWith('data:') || b.includes('\ndata:')) {
      b = b.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('\n');
    }
    return b.trim() ? JSON.parse(b) : {};
  }

  _decode(resp) {
    if (resp.error) throw new LingxingError('领星 MCP 错误: ' + String(resp.error.message || '').slice(0, 200));
    const res = resp.result ?? resp;
    if (res && res.isError) {
      const txt = (res.content || []).filter((c) => c && c.type === 'text').map((c) => c.text || '').join(' ');
      throw new LingxingError('领星调用失败: ' + txt.slice(0, 200));
    }
    let obj = res && res.structuredContent;
    if (obj == null) {
      for (const c of (res && res.content) || []) {
        if (c.type === 'text') {
          try { obj = JSON.parse(c.text); } catch { obj = c.text; }
          break;
        }
      }
    }
    if (obj && typeof obj === 'object' && obj.success === false) {
      throw new LingxingError('领星返回 code=' + obj.code + ' msg=' + obj.msg);
    }
    if (typeof obj === 'string') throw new LingxingError('领星返回异常: ' + obj.slice(0, 200));
    return obj;
  }

  async call(name, args) {
    if (!this.key) throw new LingxingError('未配置 LINGXING_MCP_KEY');
    if (this.sid == null) {
      await this._rpc('initialize', {
        protocolVersion: '2025-03-26',
        capabilities: {},
        clientInfo: { name: 'agimia-erp-logistics-progress', version: '1' },
      });
      try { await this._post({ jsonrpc: '2.0', method: 'notifications/initialized' }); } catch {}
    }
    const wait = this.last + 0.75 - Date.now() / 1000;
    if (wait > 0) await new Promise((r) => setTimeout(r, wait * 1000));
    this.last = Date.now() / 1000;
    return this._decode(await this._rpc('tools/call', { name, arguments: args }));
  }

  async action(toolId, params) {
    const env = await this.call('action', { toolId, params });
    if (env && typeof env === 'object') {
      if (env.approval_ref || (env.data && env.data.approval_ref)) {
        throw new LingxingError('领星查询需要审批，已停止');
      }
    }
    let payload = env && typeof env === 'object' && 'data' in env ? env.data : env;
    if (payload && typeof payload === 'object' && payload.success === false) {
      throw new LingxingError('领星返回 code=' + payload.code + ' msg=' + payload.msg);
    }
    if (payload && typeof payload === 'object' && payload.data && (typeof payload.data === 'object' || Array.isArray(payload.data))) {
      payload = payload.data;
    }
    return payload;
  }

  exact(text, code) {
    const re = new RegExp('(?<![A-Za-z0-9])' + code.replace(/[.*+?^$\{\}()|[\]\\]/g, '\\$&') + '(?![A-Za-z0-9])', 'i');
    return re.test(String(text || ''));
  }

  _note(row) {
    for (const k of this.NOTE_KEYS) {
      if (row && row[k]) return row[k];
    }
    const ext = (row && row.ext_data) || {};
    return ext.remark || '';
  }

  async scan() {
    if (this._rows != null) return this._rows;
    const end = new Date();
    const start = new Date(end.getTime() - (this.days - 1) * 86400000);
    const fmt = (d) => d.toISOString().slice(0, 10);
    const rows = [];
    let page = 1;
    while (page < 200) {
      const data = await this.action(this.LIST, {
        dateType: 'create_time',
        dateValue: fmt(start) + ',' + fmt(end),
        current_page: page,
        page_size: 50,
        is_delete: 0,
      });
      let items = Array.isArray(data) ? data : (data && (data.list || data.items)) || [];
      if (items && typeof items === 'object' && !Array.isArray(items)) items = items.list || [];
      const total = data && typeof data === 'object' && !Array.isArray(data) ? data.total : null;
      for (const it of items) {
        if (numberOr(it.is_delete) === 1 || [20, 51].includes(numberOr(it.status))) continue;
        const tracking = [it.logistics_tracking_number, (it.ext_data || {}).tracking_number, it.tracking_number]
          .filter((x) => typeof x === 'string')
          .join(' ');
        rows.push({ id: it.overseas_order_no, remark: this._note(it), tracking, raw: it });
      }
      if (!items.length || items.length < 50 || (total != null && page * 50 >= Number(total))) break;
      page += 1;
    }
    this._rows = rows;
    return rows;
  }

  async detail(oid, base) {
    if (this._details[oid]) return this._details[oid];
    let d = await this.action(this.DETAIL, { overseas_order_no: oid });
    if (Array.isArray(d)) d = d.find((x) => x.overseas_order_no === oid) || {};
    if (d.overseas_order_no !== oid) throw new LingxingError('备货单详情单号不一致 ' + oid);
    const wh = d.r_wname || (d.ext_data || {}).r_wname || (base && base.r_wname) || '';
    const items = (d.products || []).map((p) => ({
      name: p.product_name,
      sku: p.sku,
      qty: p.stock_num,
      warehouse: wh,
    }));
    const o = { id: oid, note: this._note(d) || this._note(base), warehouse: wh, items };
    this._details[oid] = o;
    return o;
  }

  async linkedOrders(code) {
    try {
      const data = await this.action('logistics_head_order_list', {
        offset: 0,
        length: 200,
        date_field: 'order_time',
        search_field: 'logistics_tracking_number',
        search_value: code,
      });
      const ids = new Set();
      for (const row of (data && data.list) || []) {
        if (!this.exact(row.logistics_tracking_number, code)) continue;
        for (const ref of String(row.ref_order_no || '').split(/\s+/)) {
          for (const x of ref.split(/[,，;；]+/)) {
            if (/^OWS\d+$/.test(x.trim())) ids.add(x.trim());
          }
        }
      }
      return ids;
    } catch {
      return new Set();
    }
  }

  async lookup(code) {
    const rows = await this.scan();
    let matches = rows.filter((r) => this.exact(r.remark, code));
    let mode = '备注';
    if (!matches.length) {
      matches = rows.filter((r) => this.exact(r.tracking, code) && !CODE_RE.test(r.remark || ''));
      CODE_RE.lastIndex = 0;
      mode = '追踪号';
    }
    if (!matches.length) {
      const refs = await this.linkedOrders(code);
      matches = rows.filter((r) => refs.has(r.id) && !CODE_RE.test(r.remark || ''));
      CODE_RE.lastIndex = 0;
      mode = '头程物流单关联';
    }
    const orders = [];
    const seen = new Set();
    for (const r of matches) {
      if (!r.id || seen.has(r.id)) continue;
      seen.add(r.id);
      const o = await this.detail(r.id, r.raw);
      if (mode === '备注' && !this.exact(o.note, code)) throw new LingxingError('详情备注与列表不一致 ' + r.id);
      CODE_RE.lastIndex = 0;
      if (mode !== '备注' && !this.exact(o.note, code) && CODE_RE.test(o.note || '')) continue;
      CODE_RE.lastIndex = 0;
      orders.push(o);
    }
    const items = orders.flatMap((o) => o.items);
    return { matched: items.length > 0, mode, orders: orders.map((o) => o.id), items };
  }

  invalidate() {
    this._rows = null;
    this._details = {};
  }
}

module.exports = { Lingxing, LingxingError };
