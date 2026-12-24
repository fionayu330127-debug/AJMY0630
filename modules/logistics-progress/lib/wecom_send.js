'use strict';

// Sends a logistics detail (one text note + one Excel file) to the logistics WeCom group
// through the group message-push bot. The push address is read from a restricted config
// file and is never logged or returned.

const fs = require('node:fs');

const DEFAULT_CONFIG = '/opt/agimia-erp-shell/config/logistics-group-webhook';
const TIMEOUT_MS = 30000;

function configPath() {
  return process.env.LOGISTICS_GROUP_HOOK_FILE || DEFAULT_CONFIG;
}

function loadHook() {
  let raw;
  try {
    raw = fs.readFileSync(configPath(), 'utf8').trim();
  } catch (e) {
    return { ok: false, reason: '未配置物流群消息推送地址（配置文件不可读）' };
  }
  let u;
  try { u = new URL(raw); } catch (e) {
    return { ok: false, reason: '物流群消息推送地址格式不正确' };
  }
  if (u.protocol !== 'https:' || u.hostname !== 'qyapi.weixin.qq.com' || u.pathname !== '/cgi-bin/webhook/send' || !u.searchParams.get('key')) {
    return { ok: false, reason: '物流群消息推送地址格式不正确' };
  }
  return { ok: true, url: u };
}

function hookStatus() {
  const h = loadHook();
  return h.ok ? { loaded: true } : { loaded: false, reason: h.reason };
}

async function postRaw(url, body, contentType) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': contentType },
    body,
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  let data = {};
  try { data = await res.json(); } catch (e) { data = {}; }
  return { http: res.status, errcode: data.errcode, errmsg: data.errmsg, media_id: data.media_id };
}

function describe(step, r) {
  return step + '失败（HTTP ' + r.http + '，errcode ' + r.errcode + (r.errmsg ? '，' + String(r.errmsg).slice(0, 80) : '') + '）';
}

function safeErr(e) {
  const name = e && e.name ? e.name : 'Error';
  if (name === 'TimeoutError' || name === 'AbortError') return '请求超时';
  return '网络错误 ' + name;
}

function multipart(fileName, blob) {
  const boundary = '----WeComLogistics' + Math.random().toString(16).slice(2) + Date.now().toString(16);
  const safeName = String(fileName).replace(/["\r\n]/g, '_');
  const head = Buffer.from(
    '--' + boundary + '\r\n' +
    'Content-Disposition: form-data; name="media"; filename="' + safeName + '"; filelength=' + blob.length + '\r\n' +
    'Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n',
    'utf8'
  );
  const tail = Buffer.from('\r\n--' + boundary + '--\r\n', 'utf8');
  return { body: Buffer.concat([head, blob, tail]), contentType: 'multipart/form-data; boundary=' + boundary };
}

// Returns { ok: true } or { ok: false, error, text_sent }
async function sendDetailToGroup({ text, filePath, fileName }) {
  const h = loadHook();
  if (!h.ok) return { ok: false, error: h.reason, text_sent: false };
  const u = h.url;
  const sendUrl = u.toString();
  let textSent = false;
  try {
    const t = await postRaw(sendUrl, Buffer.from(JSON.stringify({ msgtype: 'text', text: { content: text } }), 'utf8'), 'application/json; charset=utf-8');
    if (t.errcode !== 0) return { ok: false, error: describe('文字消息', t), text_sent: false };
    textSent = true;

    const blob = fs.readFileSync(filePath);
    const up = new URL(sendUrl);
    up.pathname = '/cgi-bin/webhook/upload_media';
    up.searchParams.set('type', 'file');
    const mp = multipart(fileName, blob);
    const ur = await postRaw(up.toString(), mp.body, mp.contentType);
    if (ur.errcode !== 0 || !ur.media_id) return { ok: false, error: '文字已发送，' + describe('Excel 上传', ur), text_sent: true };

    const fr = await postRaw(sendUrl, Buffer.from(JSON.stringify({ msgtype: 'file', file: { media_id: ur.media_id } }), 'utf8'), 'application/json; charset=utf-8');
    if (fr.errcode !== 0) return { ok: false, error: '文字已发送，' + describe('Excel 文件', fr), text_sent: true };
    return { ok: true, text_sent: true };
  } catch (e) {
    return { ok: false, error: (textSent ? '文字已发送，' : '') + '发送异常：' + safeErr(e), text_sent: textSent };
  }
}

module.exports = { sendDetailToGroup, hookStatus, configPath };
