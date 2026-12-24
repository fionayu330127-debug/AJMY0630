'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

const COLUMNS = ['物流单号', '群内物流进展', '商品名称', 'SKU', '系统备货数量', '收货仓库', '领星查询结果'];
const CHANNEL_LABEL = {
  internal: 'ERP内部填写',
  external: '企业外链接填写',
};

function openStore(dataDir) {
  fs.mkdirSync(dataDir, { recursive: true });
  const dbPath = path.join(dataDir, 'logistics_progress.sqlite');
  const db = new DatabaseSync(dbPath);
  db.exec(`
    CREATE TABLE IF NOT EXISTS submissions(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      created_at TEXT,
      channel TEXT,
      submitter TEXT,
      raw_text TEXT,
      parse_ok INTEGER,
      parse_note TEXT,
      codes TEXT,
      lookup_seconds REAL,
      excel_path TEXT,
      status TEXT
    );
    CREATE TABLE IF NOT EXISTS detail_rows(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      submission_id INTEGER,
      物流单号 TEXT,
      群内物流进展 TEXT,
      商品名称 TEXT,
      SKU TEXT,
      系统备货数量 TEXT,
      收货仓库 TEXT,
      领星查询结果 TEXT
    );
    CREATE TABLE IF NOT EXISTS would_send(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      submission_id INTEGER,
      at TEXT,
      target TEXT,
      text_note TEXT,
      file_path TEXT,
      file_sha256 TEXT,
      sent INTEGER DEFAULT 0
    );
  `);
  return db;
}

function nowShanghai() {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
    hour12: false,
  }).format(new Date()).replace(',', '');
}

module.exports = { openStore, COLUMNS, CHANNEL_LABEL, nowShanghai };
