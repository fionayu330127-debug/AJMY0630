'use strict';

const path = require('node:path');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const express = require('express');
const { parseIntake } = require('./lib/parse');
const { Lingxing, LingxingError } = require('./lib/lingxing');
const { buildXlsx, sha256 } = require('./lib/xlsx');
const { openStore, COLUMNS, CHANNEL_LABEL, nowShanghai } = require('./lib/store');
const { sendDetailToGroup, hookStatus } = require('./lib/wecom_send');

const ROOT = __dirname;
const PUBLIC_DIR = path.join(ROOT, 'public');
const DATA_DIR = path.join(ROOT, 'data');
const OUT_DIR = path.join(ROOT, 'outputs');

function createLogisticsProgress({ getSessionUser, sendError }) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const db = openStore(DATA_DIR);
  // Startup only reports whether the group push address is configured. It never sends anything,
  // so existing submissions are not sent or resent on restart.
  {
    const hs = hookStatus();
    console.log('logistics-progress: auto-send to logistics group enabled; push address ' + (hs.loaded ? 'loaded' : 'NOT loaded: ' + hs.reason));
  }

  let lx = null;
  let lxScannedAt = 0;
  const lxLock = { busy: Promise.resolve() };

  function getLx() {
    if (!lx || Date.now() - lxScannedAt > 600000) {
      lx = new Lingxing({ days: 180 });
      lxScannedAt = Date.now();
    }
    return lx;
  }

  async function withLx(fn) {
    let release;
    const prev = lxLock.busy;
    lxLock.busy = new Promise((r) => { release = r; });
    await prev;
    try { return await fn(getLx()); }
    finally { release(); }
  }

  async function buildRows(groups) {
    return withLx(async (client) => {
      let liveOk = true;
      let liveErr = '';
      try {
        await client.scan();
      } catch (e) {
        liveOk = false;
        liveErr = String(e.message || e).slice(0, 200);
      }
      const rows = [];
      for (const g of groups) {
        const code = g.code;
        const status = g.status;
        let result;
        if (liveOk) {
          try {
            const r = await client.lookup(code);
            result = r.matched
              ? { items: r.items, result: '已匹配' }
              : { items: [], result: '未找到' };
          } catch (e) {
            liveOk = false;
            liveErr = String(e.message || e).slice(0, 200);
            result = { items: [], result: '领星查询失败：' + liveErr };
          }
        } else {
          result = { items: [], result: '领星查询暂不可用：' + liveErr };
        }
        if (result.items && result.items.length) {
          const merged = new Map();
          for (const it of result.items) {
            const sku = String(it.sku || '');
            if (!merged.has(sku)) merged.set(sku, { ...it });
            else {
              const cur = merged.get(sku);
              const q1 = Number(cur.qty);
              const q2 = Number(it.qty);
              if (Number.isFinite(q1) && Number.isFinite(q2)) cur.qty = q1 + q2;
            }
          }
          for (const [sku, it] of merged) {
            let q = it.qty;
            if (typeof q === 'number' && Number.isInteger(q)) q = q;
            rows.push({
              物流单号: code,
              群内物流进展: status,
              商品名称: it.name || '',
              SKU: sku,
              系统备货数量: q == null || q === '' ? '' : String(q),
              收货仓库: it.warehouse || '',
              领星查询结果: result.result,
            });
          }
        } else {
          rows.push({
            物流单号: code,
            群内物流进展: status,
            商品名称: '',
            SKU: '',
            系统备货数量: '',
            收货仓库: '',
            领星查询结果: result.result,
          });
        }
      }
      return { rows, liveOk };
    });
  }

  function insertSubmission({ channel, submitter, rawText, parseOk, parseNote, status }) {
    const stmt = db.prepare(
      'INSERT INTO submissions(created_at,channel,submitter,raw_text,parse_ok,parse_note,status) VALUES (?,?,?,?,?,?,?)'
    );
    const info = stmt.run(nowShanghai(), channel, submitter, rawText, parseOk ? 1 : 0, parseNote || '', status);
    return Number(info.lastInsertRowid);
  }

  async function processSubmission(channel, submitter, text) {
    const t0 = Date.now();
    const parsed = parseIntake(text);
    const subId = insertSubmission({
      channel,
      submitter,
      rawText: text,
      parseOk: parsed.ok,
      parseNote: parsed.ok ? (parsed.warnings || []).join('；') : (parsed.error || ''),
      status: '处理中',
    });
    if (!parsed.ok) {
      db.prepare('UPDATE submissions SET status=? WHERE id=?').run('未识别到物流单号，未查询、未生成明细', subId);
      return { ok: false, submission_id: subId, error: parsed.error };
    }
    const { rows, liveOk } = await buildRows(parsed.groups);
    const buf = buildXlsx(COLUMNS, rows);
    const stamp = nowShanghai().replace(/[-:\s]/g, '').replace(/,/g, '');
    const excelName = '物流明细_提交' + subId + '_' + stamp + '.xlsx';
    const excelPath = path.join(OUT_DIR, excelName);
    await fsp.writeFile(excelPath, buf);
    const secs = Math.round((Date.now() - t0) / 100) / 10;
    const codes = parsed.groups.map((g) => g.code);
    const matched = [...new Set(rows.filter((r) => String(r.领星查询结果).startsWith('已匹配')).map((r) => r.物流单号))];
    const note =
      '【物流明细】' + (CHANNEL_LABEL[channel] || channel) + '：' + submitter + '\n' +
      '物流单号：' + codes.join('、') + '\n' +
      '商品明细 ' + rows.length + ' 行，已匹配 ' + matched.length + '/' + codes.length + ' 个单号，详见附件 Excel。';
    const digest = sha256(buf);
    const insDetail = db.prepare(
      'INSERT INTO detail_rows(submission_id,物流单号,群内物流进展,商品名称,SKU,系统备货数量,收货仓库,领星查询结果) VALUES (?,?,?,?,?,?,?,?)'
    );
    for (const r of rows) {
      insDetail.run(subId, r.物流单号, r.群内物流进展, r.商品名称, r.SKU, r.系统备货数量, r.收货仓库, r.领星查询结果);
    }
    db.prepare('UPDATE submissions SET codes=?, lookup_seconds=?, excel_path=?, status=? WHERE id=?').run(
      JSON.stringify(codes),
      secs,
      excelPath,
      '已生成明细（未发送到群）',
      subId
    );
    // Record what will be sent, then send it to the logistics group right away.
    const wsInfo = db.prepare(
      'INSERT INTO would_send(submission_id,at,target,text_note,file_path,file_sha256,sent) VALUES (?,?,?,?,?,?,0)'
    ).run(
      subId,
      nowShanghai(),
      '奥吉米亚-采购物流对接群 / 奥吉米亚采购物流robot（待发送）',
      note,
      excelPath,
      digest
    );
    const wsId = Number(wsInfo.lastInsertRowid);
    let send;
    try {
      send = await sendDetailToGroup({ text: note, filePath: excelPath, fileName: excelName });
    } catch (e) {
      send = { ok: false, error: '发送异常' };
    }
    let sendStatus;
    try {
      if (send.ok) {
        sendStatus = '已发送到群';
        db.prepare('UPDATE would_send SET sent=1, target=? WHERE id=?').run(
          '奥吉米亚-采购物流对接群 / 奥吉米亚采购物流robot（已自动发送 ' + nowShanghai() + '）', wsId);
        db.prepare('UPDATE submissions SET status=? WHERE id=?').run('已生成明细，已自动发送到群', subId);
      } else {
        const err = String(send.error || '未知原因').slice(0, 200);
        sendStatus = '发送到群失败：' + err;
        db.prepare('UPDATE would_send SET sent=0, target=? WHERE id=?').run(
          '奥吉米亚-采购物流对接群 / 奥吉米亚采购物流robot（发送失败：' + err + '）', wsId);
        db.prepare('UPDATE submissions SET status=? WHERE id=?').run('已生成明细，发送到群失败：' + err, subId);
      }
    } catch (e) {
      sendStatus = send && send.ok ? '已发送到群' : '发送到群失败';
      console.error('logistics send status update failed for submission', subId);
    }
    console.log('logistics submission', subId, 'group send:', send && send.ok ? 'sent' : 'failed: ' + String((send && send.error) || '').slice(0, 200));
    return {
      ok: true,
      submission_id: subId,
      codes,
      rows,
      excel_name: excelName,
      seconds: secs,
      lingxing_live_ok: liveOk,
      would_send_text: note,
      sent_to_group: !!(send && send.ok),
      send_status: sendStatus,
    };
  }

  function sendHtml(res, file) {
    res.setHeader('Cache-Control', 'no-store');
    res.sendFile(path.join(PUBLIC_DIR, file));
  }

  const fillRouter = express.Router();
  fillRouter.use(express.urlencoded({ extended: false }));
  fillRouter.use(express.json({ limit: '100kb' }));

  fillRouter.get(['/', '/index.html'], (req, res) => sendHtml(res, 'fill.html'));

  fillRouter.post('/api/submit', async (req, res) => {
    try {
      const who = String(req.body.who || '').trim() || '未填写';
      const text = String(req.body.text || '');
      const result = await processSubmission('external', '外部：' + who, text);
      if (!result.ok) return res.status(400).json(result);
      res.json(result);
    } catch (err) {
      console.error('logistics external submit failed', err && err.message);
      sendError(res, 500, '提交处理失败');
    }
  });

  // ---- External viewing of submission records, gated by a viewing password (server-side only). ----
  // The password file lives outside the public directory and is never sent to the browser.
  const crypto = require('node:crypto');
  const VIEW_PW_FILE = '/home/ecs-user/.agimia-logistics-view-password';
  const VIEW_TTL_MS = 8 * 3600 * 1000;
  const VIEW_MAX_FAILS = 5;
  const VIEW_BLOCK_MS = 10 * 60 * 1000;
  const viewSessions = new Map(); // token -> expiry ms
  const viewFails = new Map(); // client -> { n, until }

  function viewPassword() {
    try { return fs.readFileSync(VIEW_PW_FILE, 'utf8').trim(); } catch (e) { return ''; }
  }
  function viewSha(s) { return crypto.createHash('sha256').update(String(s), 'utf8').digest(); }
  function viewPasswordOk(input) {
    const pw = viewPassword();
    if (!pw) return false;
    return crypto.timingSafeEqual(viewSha(input), viewSha(pw));
  }
  function viewCookies(req) {
    const out = {};
    for (const part of String(req.headers.cookie || '').split(';')) {
      const i = part.indexOf('=');
      if (i > 0) {
        try { out[part.slice(0, i).trim()] = decodeURIComponent(part.slice(i + 1).trim()); } catch (e) { /* ignore */ }
      }
    }
    return out;
  }
  function viewUnlocked(req) {
    const t = viewCookies(req).lf_view;
    if (!t || !/^[0-9a-f]{48}$/.test(t)) return false;
    const exp = viewSessions.get(t);
    if (!exp || exp < Date.now()) { viewSessions.delete(t); return false; }
    return true;
  }
  function viewClient(req) { return String(req.socket.remoteAddress || ''); }
  function sendPublicHtml(res, code, file, error) {
    let body = fs.readFileSync(path.join(PUBLIC_DIR, file), 'utf8');
    if (file === 'password.html') body = body.replace('{{ERROR}}', error ? '<p class="err">' + error + '</p>' : '');
    res.status(code).setHeader('Cache-Control', 'no-store');
    res.type('html').send(body);
  }
  function viewPasswordPage(res, code, error) { sendPublicHtml(res, code, 'password.html', error); }
  function viewDenyJson(res) {
    res.setHeader('Cache-Control', 'no-store');
    return res.status(401).json({ ok: false, error: '需要查看密码' });
  }

  fillRouter.get('/records', (req, res) => {
    if (viewUnlocked(req)) return sendPublicHtml(res, 200, 'records_external.html');
    return viewPasswordPage(res, 200, '');
  });

  fillRouter.post('/records/unlock', (req, res) => {
    const ip = viewClient(req);
    const now = Date.now();
    const f = viewFails.get(ip) || { n: 0, until: 0 };
    if (f.until > now) return viewPasswordPage(res, 429, '密码错误次数过多，请 10 分钟后再试。');
    if (f.until && f.until <= now) { f.until = 0; f.n = 0; }
    const pw = String((req.body && req.body.password) || '');
    if (!viewPasswordOk(pw)) {
      f.n += 1;
      if (f.n >= VIEW_MAX_FAILS) { f.until = now + VIEW_BLOCK_MS; f.n = 0; }
      viewFails.set(ip, f);
      console.log('logistics external view: wrong viewing password');
      return viewPasswordPage(res, 401, '密码不正确，请重新输入。');
    }
    viewFails.delete(ip);
    for (const [k, exp] of viewSessions) if (exp < now) viewSessions.delete(k);
    const t = crypto.randomBytes(24).toString('hex');
    viewSessions.set(t, now + VIEW_TTL_MS);
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Set-Cookie', 'lf_view=' + t + '; Path=/logistics-fill; HttpOnly; SameSite=Lax; Max-Age=' + (VIEW_TTL_MS / 1000));
    return res.redirect(303, '/logistics-fill/records');
  });

  fillRouter.get('/records/lock', (req, res) => {
    const t = viewCookies(req).lf_view;
    if (t) viewSessions.delete(t);
    res.setHeader('Set-Cookie', 'lf_view=; Path=/logistics-fill; HttpOnly; SameSite=Lax; Max-Age=0');
    return res.redirect(303, '/logistics-fill/');
  });

  fillRouter.get('/api/submissions', (req, res) => {
    if (!viewUnlocked(req)) return viewDenyJson(res);
    const submissions = db.prepare('SELECT * FROM submissions ORDER BY id DESC LIMIT 200').all();
    const details = db.prepare(
      'SELECT d.*, s.channel, s.submitter FROM detail_rows d JOIN submissions s ON s.id=d.submission_id ORDER BY d.id DESC LIMIT 1000'
    ).all();
    const wouldSend = db.prepare('SELECT * FROM would_send ORDER BY id DESC LIMIT 200').all();
    res.setHeader('Cache-Control', 'no-store');
    res.json({
      columns: COLUMNS,
      channel_label: CHANNEL_LABEL,
      submissions,
      details,
      would_send: wouldSend,
    });
  });

  fillRouter.get('/api/file/:id', (req, res) => {
    if (!viewUnlocked(req)) {
      res.setHeader('Cache-Control', 'no-store');
      return res.status(401).type('text').send('需要查看密码');
    }
    const id = Number(req.params.id);
    const row = Number.isInteger(id) ? db.prepare('SELECT excel_path FROM submissions WHERE id=?').get(id) : null;
    if (!row || !row.excel_path || !fs.existsSync(row.excel_path)) {
      return sendError(res, 404, '文件不存在');
    }
    res.setHeader('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
    res.setHeader('Content-Disposition', 'attachment; filename="logistics-' + id + '.xlsx"');
    res.sendFile(path.resolve(row.excel_path));
  });

  const progressRouter = express.Router();
  progressRouter.use(express.urlencoded({ extended: false }));
  progressRouter.use(express.json({ limit: '100kb' }));

  async function requireUser(req, res) {
    const user = await getSessionUser(req);
    if (!user) {
      sendError(res, 401, '未登录');
      return null;
    }
    return user;
  }

  progressRouter.get(['/', '/index.html'], async (req, res) => {
    const user = await getSessionUser(req);
    if (!user) return res.status(401).type('html').send('<!doctype html><meta charset=utf-8><p>请先登录 ERP 后再打开物流进展填报。</p><p><a href="/">返回登录</a></p>');
    sendHtml(res, 'internal.html');
  });

  progressRouter.get('/records', async (req, res) => {
    const user = await getSessionUser(req);
    if (!user) return res.status(401).type('html').send('<!doctype html><meta charset=utf-8><p>请先登录 ERP 后再查看物流提交记录。</p><p><a href="/">返回登录</a></p>');
    sendHtml(res, 'records.html');
  });

  progressRouter.get('/api/me', async (req, res) => {
    const user = await requireUser(req, res);
    if (!user) return;
    res.json({ user: { id: user.id, name: user.name } });
  });

  progressRouter.post('/api/submit', async (req, res) => {
    try {
      const user = await requireUser(req, res);
      if (!user) return;
      const text = String(req.body.text || '');
      const result = await processSubmission('internal', user.name || String(user.id), text);
      if (!result.ok) return res.status(400).json(result);
      res.json(result);
    } catch (err) {
      console.error('logistics internal submit failed', err && err.message);
      sendError(res, 500, '提交处理失败');
    }
  });

  progressRouter.get('/api/submissions', async (req, res) => {
    const user = await requireUser(req, res);
    if (!user) return;
    const submissions = db.prepare('SELECT * FROM submissions ORDER BY id DESC LIMIT 200').all();
    const details = db.prepare(
      'SELECT d.*, s.channel, s.submitter FROM detail_rows d JOIN submissions s ON s.id=d.submission_id ORDER BY d.id DESC LIMIT 1000'
    ).all();
    const wouldSend = db.prepare('SELECT * FROM would_send ORDER BY id DESC LIMIT 200').all();
    res.json({
      columns: COLUMNS,
      channel_label: CHANNEL_LABEL,
      submissions,
      details,
      would_send: wouldSend,
    });
  });

  progressRouter.get('/api/file/:id', async (req, res) => {
    const user = await requireUser(req, res);
    if (!user) return;
    const id = Number(req.params.id);
    const row = db.prepare('SELECT excel_path FROM submissions WHERE id=?').get(id);
    if (!row || !row.excel_path || !fs.existsSync(row.excel_path)) {
      return sendError(res, 404, '文件不存在');
    }
    res.setHeader('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
    res.setHeader('Content-Disposition', 'attachment; filename="logistics-' + id + '.xlsx"');
    res.sendFile(path.resolve(row.excel_path));
  });

  return { fillRouter, progressRouter };
}

module.exports = { createLogisticsProgress };
