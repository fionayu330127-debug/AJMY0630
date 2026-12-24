'use strict';

const CODE_RE = /(?<![A-Za-z0-9])DQ\d{7}HH(?![A-Za-z0-9])/gi;

function stripOuterBrackets(s) {
  let t = String(s || '').trim();
  if (!t) return '';
  for (let i = 0; i < 3; i++) {
    if (/^[（(]/.test(t) && /[）)]$/.test(t)) { t = t.slice(1, -1).trim(); continue; }
    if (/^[（(]/.test(t)) { t = t.slice(1).trim(); continue; }
    if (/[）)]$/.test(t)) { t = t.slice(0, -1).trim(); continue; }
    break;
  }
  return t.replace(/^[：:\s，,\-]+/, '').replace(/[;；，,\s]+$/, '').trim();
}

function parseMessage(text) {
  if (typeof text !== 'string' || !text.trim()) return [];
  const result = new Map();
  const matches = [...text.matchAll(CODE_RE)];
  for (const [i, match] of matches.entries()) {
    const code = match[0].toUpperCase();
    let status = text.slice(match.index + match[0].length, matches[i + 1]?.index ?? text.length);
    status = stripOuterBrackets(status);
    if (!status) continue;
    if (!result.has(code)) result.set(code, new Set());
    result.get(code).add(status);
  }
  return Array.from(result, ([code, set]) => ({ code, status: [...set].join(' / ') }));
}

function parseIntake(raw) {
  if (typeof raw !== 'string') return { ok: false, error: '内容无效' };
  if (raw.length > 16000) return { ok: false, error: '内容过长，请分批提交。' };
  const warnings = [];
  const seen = new Set();
  const groups = [];
  const lines = raw.replace(/\r\n/g, '\n').split('\n');
  for (let i = 0; i < lines.length; i++) {
    let line = lines[i].trim();
    if (!line || line === '@物流助手') continue;
    line = line.replace(/^@物流助手\s*/, '');
    const pair = parseMessage(line);
    if (pair.length === 0) {
      if (/DQ/i.test(line)) warnings.push('第 ' + (i + 1) + ' 行未能识别单号或进展');
      continue;
    }
    for (const g of pair) {
      if (seen.has(g.code)) {
        const existing = groups.find((x) => x.code === g.code);
        if (existing && !existing.status.split(' / ').includes(g.status)) {
          existing.status += ' / ' + g.status;
        }
        continue;
      }
      seen.add(g.code);
      groups.push({ code: g.code, status: g.status });
    }
  }
  if (groups.length === 0) {
    const all = parseMessage(raw);
    if (all.length) return { ok: true, groups: all, warnings: ['已按整段文本解析'] };
    return { ok: false, error: '未识别到物流单号，请按“DQ2996718HH 货到东京，预收货”填写。' };
  }
  return { ok: true, groups, warnings };
}

module.exports = { CODE_RE, parseMessage, parseIntake };
