require('dotenv').config();

const path = require('node:path');
const crypto = require('node:crypto');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const { pipeline } = require('node:stream/promises');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { Pool } = require('pg');

const TK_DIR = path.join(__dirname, 'modules', 'tk-creator-system');
const TK_DATA_DIR = path.join(TK_DIR, 'data');
const OPERATION_CENTER_DIR = path.join(__dirname, 'modules', 'operation-center');
const ABA_DATA_DIR = path.join(__dirname, 'modules', 'aba-data-system');
const TK_TREND_DIR = path.join(__dirname, 'modules', 'tk-trend-system');
const PRODUCT_TEST_DIR = path.join(__dirname, 'modules', 'product-test-system');
const AI_IMAGE_DIR = path.join(__dirname, 'modules', 'ai-image-system');
const AI_VIDEO_DIR = path.join(__dirname, 'modules', 'ai-video-system', 'public');
const AI_VIDEO_DATA_DIR = path.join(__dirname, 'modules', 'ai-video-system', 'data');
const AI_VIDEO_UPLOAD_DIR = path.join(AI_VIDEO_DATA_DIR, 'uploads');
const AI_VIDEO_STORE = path.join(AI_VIDEO_DATA_DIR, 'store.json');
const AI_VIDEO_OUTPUT_DIR = path.join(AI_VIDEO_DATA_DIR, 'products');
const execFileAsync = promisify(execFile);
const INVENTORY_SHIPMENT_DIR = path.join(__dirname, 'inventory-shipment-system');
const {
  loadSharedAiModelEnv,
  getAiTextModelConfig,
  describeMissingAiTextModelConfig,
  describeCopyFissionError,
} = require(path.join(__dirname, 'modules', 'ai-video-system', 'loadSharedAiModelEnv'));
// Reuse CCTQ/OpenAI settings already kept in the AI image module env.
// Only fills missing model-related keys; never imports PORT or DATABASE_URL.
loadSharedAiModelEnv(path.join(AI_IMAGE_DIR, '.env'));
const express = require('express');
process.env.TK_CREATOR_DATA_DIR ||= TK_DATA_DIR;
const tkApp = require(path.join(TK_DIR, 'server.js'));
const abaDataApp = require(path.join(ABA_DATA_DIR, 'server.js'));
const tkTrendApp = require(path.join(TK_TREND_DIR, 'server.js'));
const tkDb = require(path.join(TK_DIR, 'db.js'));
const productTestApp = require(path.join(PRODUCT_TEST_DIR, 'server.js'));
const aiImageApp = require(path.join(AI_IMAGE_DIR, 'server.js'));
const inventoryShipmentApp = require(path.join(INVENTORY_SHIPMENT_DIR, 'server.js'));
const { createOperationCenter } = require(path.join(OPERATION_CENTER_DIR, 'server.js'));
const { createLogisticsProgress } = require(path.join(__dirname, 'modules', 'logistics-progress', 'server.js'));
const { createVideoV2 } = require(path.join(__dirname, 'modules', 'ai-video-system', 'v2', 'server.js'));
const aiVideoMixEngine = require(path.join(__dirname, 'modules', 'ai-video-system', 'mixEngine'));
const { displayNameFromUpload, applyMaterialUpdate } = require(path.join(__dirname, 'modules', 'ai-video-system', 'materialMeta'));

const app = express();
const PORT = Number(process.env.PORT || 3001);
const ROOT = __dirname;
const DATABASE_URL =
  process.env.DATABASE_URL ||
  'postgres://postgres:agimia_erp_2026@127.0.0.1:5432/agimia_erp';
const LINGXING_OPENAPI_BASE = process.env.LINGXING_OPENAPI_BASE || 'https://openapi.lingxing.com';
const LINGXING_AMAZON_ADS_PATH = process.env.LINGXING_AMAZON_ADS_PATH || '';

const pool = new Pool({ connectionString: DATABASE_URL });

const videoV2 = createVideoV2({
  query,
  pool,
  getSessionUser,
  isAdmin: canManageTeam,
});

const members = ['余蓉', '盛峻波', '胡辉', '赵颖霖', '吕文健', '刘嘉莹'];

const emptyAiVideoStore = () => ({
  folders: { video: [], music: [], products: [] },
  tags: { video: ['开箱', '展示', '场景', '人物', '测评'], music: ['欢快', '舒缓', '燃', '温暖'] },
  materials: { video: [], music: [] },
  products: {},
  jobs: {},
});

async function readAiVideoStore() {
  try {
    const parsed = JSON.parse(await fsp.readFile(AI_VIDEO_STORE, 'utf8'));
    const defaults = emptyAiVideoStore();
    return {
      ...defaults,
      ...parsed,
      folders: { ...defaults.folders, ...(parsed.folders || {}) },
      tags: { ...defaults.tags, ...(parsed.tags || {}) },
      materials: { ...defaults.materials, ...(parsed.materials || {}) },
      products: parsed.products || {},
      jobs: parsed.jobs || {},
    };
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    return emptyAiVideoStore();
  }
}

async function writeAiVideoStore(store) {
  await fsp.mkdir(AI_VIDEO_DATA_DIR, { recursive: true });
  const temp = `${AI_VIDEO_STORE}.tmp`;
  await fsp.writeFile(temp, JSON.stringify(store, null, 2), 'utf8');
  await fsp.rename(temp, AI_VIDEO_STORE);
}

function safeFileName(name) {
  return path.basename(String(name || 'upload.bin')).replace(/[^a-zA-Z0-9._-]/g, '_');
}

function decodeAiVideoHeader(value, fallback = '') {
  try { return decodeURIComponent(String(value || fallback)); } catch { return String(value || fallback); }
}

function aiVideoBinary(packageName, fallback) {
  try {
    const value = require(packageName);
    return typeof value === 'string' ? value : value.path;
  } catch {
    return fallback;
  }
}

const FFMPEG = process.env.AI_VIDEO_FFMPEG || (
  process.platform === 'linux' && fs.existsSync('/usr/bin/ffmpeg')
    ? '/usr/bin/ffmpeg'
    : aiVideoBinary('ffmpeg-static', 'ffmpeg')
);
const FFPROBE = process.env.AI_VIDEO_FFPROBE || (
  process.platform === 'linux' && fs.existsSync('/usr/bin/ffprobe')
    ? '/usr/bin/ffprobe'
    : aiVideoBinary('ffprobe-static', 'ffprobe')
);
const AI_VIDEO_FONT = [
  '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
  '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
  'C:/Windows/Fonts/simhei.ttf',
  'C:/Windows/Fonts/msyh.ttc',
].find((file) => fs.existsSync(file)) || '';

function aiVideoProductStoredName(product) {
  if (!product) return '';
  if (product.file) return path.basename(String(product.file));
  const encoded = String(product.url || '').split('?')[0].split('/').pop();
  if (!encoded) return '';
  try {
    return path.basename(decodeURIComponent(encoded));
  } catch {
    return path.basename(encoded);
  }
}

function aiVideoProductFilePath(product) {
  const storedName = aiVideoProductStoredName(product);
  if (!storedName) return null;
  const target = path.resolve(AI_VIDEO_OUTPUT_DIR, storedName);
  const root = path.resolve(AI_VIDEO_OUTPUT_DIR);
  if (target === root || !target.startsWith(`${root}${path.sep}`)) return null;
  return target;
}

function aiVideoMaterialPath(material) {
  const encoded = String(material?.url || '').split('/').pop();
  const storedName = material?.file_name || (encoded ? decodeURIComponent(encoded) : '');
  const type = material?.type === 'music' ? 'music' : 'video';
  const target = path.resolve(AI_VIDEO_UPLOAD_DIR, type, path.basename(storedName));
  const root = path.resolve(path.join(AI_VIDEO_UPLOAD_DIR, type));
  if (!target.startsWith(`${root}${path.sep}`) || !fs.existsSync(target)) return null;
  return target;
}

async function probeDuration(file) {
  const { stdout } = await execFileAsync(FFPROBE, [
    '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', file,
  ]);
  const duration = Number.parseFloat(stdout.trim());
  if (!Number.isFinite(duration) || duration <= 0) throw new Error(`无法读取媒体时长: ${path.basename(file)}`);
  return duration;
}

async function runFfmpeg(args) {
  await execFileAsync(FFMPEG, ['-hide_banner', '-loglevel', 'error', ...args], { maxBuffer: 1024 * 1024 * 4 });
}

async function extractAiVideoFrame(file) {
  const { stdout } = await execFileAsync(FFMPEG, [
    '-hide_banner', '-loglevel', 'error', '-ss', '1', '-i', file, '-frames:v', '1',
    '-vf', 'scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2',
    '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1',
  ], { encoding: 'buffer', maxBuffer: 8 * 1024 * 1024 });
  return stdout;
}

async function analyzeSubtitleRegion(file) {
  const fallback = { found: true, lineCount: 2, x: 0.06, y: 0.08, w: 0.88, h: 0.2, method: 'fallback', confidence: 0.2 };
  const textConfig = getAiTextModelConfig();
  const apiKey = process.env.OPENAI_VISION_API_KEY || textConfig.apiKey;
  if (!apiKey) return fallback;
  try {
    const OpenAI = require('openai');
    const client = new OpenAI({ apiKey, baseURL: textConfig.baseURL || undefined });
    const image = (await extractAiVideoFrame(file)).toString('base64');
    const completion = await client.chat.completions.create({
      model: process.env.OPENAI_VISION_MODEL || textConfig.configuredModel,
      temperature: 0,
      response_format: { type: 'json_object' },
      messages: [{
        role: 'user',
        content: [
          { type: 'text', text: '分析这张 720x1280 视频抽帧，只识别画面中已经烧录的字幕，不要把商品文字、Logo 或水印当作字幕。只输出 JSON：{"found":true,"lineCount":2,"x":0.08,"y":0.78,"w":0.84,"h":0.14,"confidence":0.9}。坐标和宽高均为 0 到 1 的相对值；没有字幕时 found=false、lineCount=0。' },
          { type: 'image_url', image_url: { url: `data:image/jpeg;base64,${image}` } },
        ],
      }],
    });
    const parsed = JSON.parse(completion.choices?.[0]?.message?.content || '{}');
    if (!parsed.found || Number(parsed.lineCount) <= 0) return { found: false, lineCount: 0, method: 'vision', confidence: Number(parsed.confidence) || 0 };
    const clamp = (value, min, max) => Math.min(max, Math.max(min, Number(value) || min));
    return {
      found: true,
      lineCount: Math.min(4, Math.max(1, Math.round(Number(parsed.lineCount) || 1))),
      x: clamp(parsed.x, 0, 0.9), y: clamp(parsed.y, 0, 0.9),
      w: clamp(parsed.w, 0.05, 1), h: clamp(parsed.h, 0.04, 0.3),
      method: 'vision', confidence: clamp(parsed.confidence, 0, 1),
    };
  } catch (error) {
    console.warn('AI video subtitle analysis failed:', error.message);
    return fallback;
  }
}

function subtitleFilter(analysis, mode) {
  if (mode === 'none' || !analysis?.found) return null;
  const x = Math.round(720 * analysis.x);
  const y = Math.round(1280 * analysis.y);
  const w = Math.min(720 - x, Math.round(720 * analysis.w));
  const h = Math.min(1280 - y, Math.round(1280 * analysis.h));
  if (w < 20 || h < 20) return null;
  const main = `delogo=x=${x}:y=${y}:w=${w}:h=${h}:show=0`;
  if (analysis.method !== 'fallback') return main;
  // When vision/OCR is unavailable, cover both common burned-in subtitle bands.
  return `${main},delogo=x=43:y=922:w=634:h=230:show=0`;
}

function wrapAiVideoCopy(value, maxChars = 16) {
  const text = String(value || '').trim();
  if (!text) return '';
  const lines = [];
  for (let i = 0; i < text.length; i += maxChars) lines.push(text.slice(i, i + maxChars));
  return lines.join('\n');
}

function ffmpegDrawText(value) {
  return wrapAiVideoCopy(value)
    .replaceAll('\\', '\\\\')
    .replaceAll(':', '\\:')
    .replaceAll("'", "\\'")
    .replaceAll('%', '\\%')
    .replaceAll('\n', '\\n');
}

async function createMixedVideo({ jobId, index, videoFiles, musicFile, duration, copyText, outputFile, subtitleAnalyses, subtitleRepair, updateProgress }) {
  const temp = path.join(AI_VIDEO_DATA_DIR, 'tmp', jobId, String(index));
  await fsp.mkdir(temp, { recursive: true });
  try {
    const clipDuration = Math.max(1, duration / videoFiles.length);
    const clips = [];
    for (let i = 0; i < videoFiles.length; i += 1) {
      const clip = path.join(temp, `clip-${i}.mp4`);
      const filters = ['scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2'];
      const repair = subtitleFilter(subtitleAnalyses?.[i], subtitleRepair);
      if (repair) filters.push(repair);
      if (copyText) {
        const textFilter = [
          AI_VIDEO_FONT ? `fontfile='${AI_VIDEO_FONT.replaceAll('\\', '/')}'` : '',
          `text='${ffmpegDrawText(copyText)}'`,
          'fontcolor=white', 'fontsize=38', 'line_spacing=8',
          'x=(w-text_w)/2', 'y=h-text_h-90', 'box=1', 'boxcolor=black@0.58', 'boxborderw=14',
        ].filter(Boolean).join(':');
        filters.push(`drawtext=${textFilter}`);
      }
      filters.push('format=yuv420p');
      await runFfmpeg([
        '-y', '-stream_loop', '-1', '-i', videoFiles[i], '-t', String(clipDuration),
        '-vf', filters.join(','),
        '-an', '-r', '30', '-c:v', 'libx264', '-preset', 'veryfast', '-movflags', '+faststart', clip,
      ]);
      clips.push(clip);
      await updateProgress(15 + Math.round((i + 1) / videoFiles.length * 45));
    }
    const concatList = path.join(temp, 'concat.txt');
    const concatContent = clips.map((clip) => `file '${clip.replaceAll("'", "'\\''")}'`).join('\n');
    await fsp.writeFile(concatList, `${concatContent}\n`, 'utf8');
    const silent = path.join(temp, 'silent.mp4');
    await runFfmpeg(['-y', '-f', 'concat', '-safe', '0', '-i', concatList, '-c', 'copy', silent]);
    if (musicFile) {
      await runFfmpeg([
        '-y', '-i', silent, '-stream_loop', '-1', '-i', musicFile, '-map', '0:v:0', '-map', '1:a:0',
        '-t', String(duration), '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-shortest', outputFile,
      ]);
    } else {
      await fsp.copyFile(silent, outputFile);
    }
    await updateProgress(100);
  } finally {
    await fsp.rm(temp, { recursive: true, force: true });
  }
}

function hashPassword(password, salt) {
  return crypto.pbkdf2Sync(password, salt, 120000, 32, 'sha256').toString('hex');
}

async function query(text, params = []) {
  return pool.query(text, params);
}

async function ensureSeedData() {
  const { rows } = await query('SELECT COUNT(*)::int AS count FROM users');
  if (rows[0].count > 0) return;

  for (const name of members) {
    const salt = crypto.randomBytes(16).toString('hex');
    await query(
      `INSERT INTO users (name, login_name, role, password_salt, password_hash, status)
       VALUES ($1, $1, 'member', $2, $3, 'active')`,
      [name, salt, hashPassword('123456', salt)]
    );
  }

  const salt = crypto.randomBytes(16).toString('hex');
  await query(
    `INSERT INTO users (name, login_name, role, password_salt, password_hash, status)
     VALUES ($1, $1, 'admin', $2, $3, 'active')`,
    ['系统管理员', salt, hashPassword('123456', salt)]
  );
}

async function ensureTeamSchema() {
  await query(`
    CREATE TABLE IF NOT EXISTS team_groups (
      id SERIAL PRIMARY KEY,
      name VARCHAR(100) UNIQUE NOT NULL,
      note TEXT DEFAULT '',
      sort_order INT DEFAULT 0,
      status VARCHAR(20) DEFAULT 'active',
      created_at TIMESTAMP DEFAULT now(),
      updated_at TIMESTAMP DEFAULT now()
    )
  `);

  await query(`ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(50)`);
  await query(`ALTER TABLE users ADD COLUMN IF NOT EXISTS remark TEXT DEFAULT ''`);
  await query(`ALTER TABLE users ADD COLUMN IF NOT EXISTS team_group VARCHAR(100) DEFAULT '员工'`);
  await query(`ALTER TABLE users ADD COLUMN IF NOT EXISTS wecom_userid VARCHAR(100)`);

  const groups = [
    ['员工', 10],
    ['经理', 20],
    ['管理员', 30],
    ['BOSS', 40],
  ];

  for (const [name, sortOrder] of groups) {
    await query(
      `INSERT INTO team_groups (name, sort_order)
       VALUES ($1, $2)
       ON CONFLICT (name) DO NOTHING`,
      [name, sortOrder]
    );
  }

  await query(`UPDATE users SET team_group = '管理员' WHERE role = 'admin' AND (team_group IS NULL OR team_group = '员工')`);
  await query(`UPDATE users SET team_group = '员工' WHERE team_group IS NULL`);

  await query(`
    CREATE TABLE IF NOT EXISTS weekly_reports (
      id SERIAL PRIMARY KEY,
      user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      week_start DATE NOT NULL,
      work_content TEXT DEFAULT '',
      new_skills TEXT DEFAULT '',
      shortcomings TEXT DEFAULT '',
      needs TEXT DEFAULT '',
      next_focus TEXT DEFAULT '',
      admin_comment TEXT DEFAULT '',
      commented_by INT REFERENCES users(id) ON DELETE SET NULL,
      commented_at TIMESTAMP,
      submitted_at TIMESTAMP DEFAULT now(),
      updated_at TIMESTAMP DEFAULT now(),
      UNIQUE(user_id, week_start)
    )
  `);

  // Weekly report format version: 1 = legacy five fields, 2 = new five fields (since 2026-12-16).
  // Existing rows keep the default 1, so previously submitted reports keep the old labels.
  await query(`ALTER TABLE weekly_reports ADD COLUMN IF NOT EXISTS format_version SMALLINT NOT NULL DEFAULT 1`);

  await query(`
    CREATE TABLE IF NOT EXISTS ai_image_tasks (
      id SERIAL PRIMARY KEY,
      submitter_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      task_name VARCHAR(200) NOT NULL,
      draft JSONB,
      created_at TIMESTAMP DEFAULT now(),
      updated_at TIMESTAMP DEFAULT now()
    )
  `);
  await query(`ALTER TABLE ai_image_tasks ADD COLUMN IF NOT EXISTS draft JSONB`);

  await query(`
    CREATE TABLE IF NOT EXISTS product_sample_submissions (
      id SERIAL PRIMARY KEY,
      submitter_id INT REFERENCES users(id) ON DELETE SET NULL,
      listing_status TEXT DEFAULT '',
      urgency TEXT DEFAULT '',
      submit_date DATE,
      developer TEXT DEFAULT '',
      lister TEXT DEFAULT '',
      shipper TEXT DEFAULT '',
      product_keywords TEXT DEFAULT '',
      brand TEXT DEFAULT '',
      store_name TEXT DEFAULT '',
      delivery_method TEXT DEFAULT '',
      lead_time TEXT DEFAULT '',
      variant_attribute TEXT DEFAULT '',
      variant_name TEXT DEFAULT '',
      source_url TEXT DEFAULT '',
      product_note TEXT DEFAULT '',
      parent_asin_us TEXT DEFAULT '',
      shipping_channel TEXT DEFAULT '',
      quantity TEXT DEFAULT '',
      is_shipped TEXT DEFAULT '',
      parent_asin_au TEXT DEFAULT '',
      transparency_plan TEXT DEFAULT '',
      link_status TEXT DEFAULT '',
      price_jp TEXT DEFAULT '',
      contact_group TEXT DEFAULT '',
      start_time TEXT DEFAULT '',
      reference_text TEXT DEFAULT '',
      need_follow_sale TEXT DEFAULT '',
      erp_listed TEXT DEFAULT '',
      direct_review TEXT DEFAULT '',
      ads_enabled TEXT DEFAULT '',
      copywriting_quality TEXT DEFAULT '',
      a_plus TEXT DEFAULT '',
      sample_status TEXT DEFAULT '待审核',
      reviewer_id INT REFERENCES users(id) ON DELETE SET NULL,
      reviewed_at TIMESTAMP,
      review_note TEXT DEFAULT '',
      created_at TIMESTAMP DEFAULT now(),
      updated_at TIMESTAMP DEFAULT now()
    )
  `);

  await query(`ALTER TABLE product_sample_submissions ADD COLUMN IF NOT EXISTS sample_status TEXT DEFAULT '待审核'`);
  await query(`ALTER TABLE product_sample_submissions ADD COLUMN IF NOT EXISTS reviewer_id INT REFERENCES users(id) ON DELETE SET NULL`);
  await query(`ALTER TABLE product_sample_submissions ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP`);
  await query(`ALTER TABLE product_sample_submissions ADD COLUMN IF NOT EXISTS review_note TEXT DEFAULT ''`);
  await query(`UPDATE product_sample_submissions SET sample_status = '待审核' WHERE sample_status IS NULL OR sample_status = ''`);
}

function mondayOfWeek(date = new Date()) {
  const d = new Date(date);
  d.setHours(0, 0, 0, 0);
  const day = d.getDay() || 7;
  d.setDate(d.getDate() - day + 1);
  return d;
}

function dateOnly(date) {
  const d = new Date(date);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function weekLabel(weekStart) {
  const start = new Date(`${weekStart}T00:00:00`);
  const end = new Date(start);
  end.setDate(start.getDate() + 6);
  return `${dateOnly(start)} 至 ${dateOnly(end)}`;
}

function weekOptions(count = 16) {
  const current = mondayOfWeek();
  return Array.from({ length: count }, (_, index) => {
    const start = new Date(current);
    start.setDate(current.getDate() - index * 7);
    const value = dateOnly(start);
    return { value, label: weekLabel(value) };
  });
}

function parseCookies(cookieHeader = '') {
  return cookieHeader.split(';').reduce((acc, part) => {
    const [rawKey, ...rest] = part.trim().split('=');
    if (!rawKey) return acc;
    acc[rawKey] = decodeURIComponent(rest.join('='));
    return acc;
  }, {});
}

async function getSessionUser(req) {
  const token = parseCookies(req.headers.cookie || '').agi_session;
  if (!token) return null;

  const { rows } = await query(
    `SELECT u.id, u.name, u.role, u.team_group, s.expires_at
     FROM sessions s
     JOIN users u ON u.id = s.user_id
     WHERE s.token = $1 AND u.status = 'active'`,
    [token]
  );

  const row = rows[0];
  if (!row) return null;
  if (new Date(row.expires_at).getTime() <= Date.now()) {
    await query('DELETE FROM sessions WHERE token = $1', [token]);
    return null;
  }
  return row;
}

function canManageTeam(user) {
  return user?.role === 'admin' || user?.role === 'boss' || ['管理员', 'BOSS'].includes(user?.team_group);
}

function dashboardPayload(user) {
  return {
    user,
    stats: [
      { label: '待处理订单', value: '128', delta: '+12' },
      { label: '同步队列', value: '24', delta: '稳定' },
      { label: 'Webhook 事件', value: '96', delta: '+8' },
      { label: '今日规则', value: '17', delta: '已启用' },
    ],
    modules: [
      { name: 'TikTok API 同步', status: '连接正常', tone: 'ok' },
      { name: 'Webhook 实时推送', status: '监听中', tone: 'ok' },
      { name: 'Cron 自动规则', status: '运行中', tone: 'warn' },
      { name: 'WebSocket 消息推送', status: '待接入', tone: 'info' },
      { name: '本地数据库', status: 'PostgreSQL', tone: 'ok' },
      { name: 'TK 达人管理系统', status: '/tk/', tone: 'info' },
      { name: '库存明细', status: 'http://47.110.59.28:5174/inventory', tone: 'info' },
      { name: '库存货件', status: '/inventory/', tone: 'info' },
    ],
    timeline: [
      { time: '07:00', text: '自动同步 TikTok 店铺数据' },
      { time: '12:00', text: '自动同步 TikTok 店铺数据' },
      { time: '18:00', text: '自动同步 TikTok 店铺数据' },
      { time: '实时', text: '处理登录、模块入口和系统状态' },
    ],
  };
}

function sendError(res, status, message) {
  res.status(status).json({ error: message });
}

function maskSecret(value, visibleStart = 4, visibleEnd = 2) {
  const text = String(value || '');
  if (!text) return '';
  if (text.length <= visibleStart + visibleEnd) return '*'.repeat(text.length);
  return `${text.slice(0, visibleStart)}${'*'.repeat(Math.max(4, text.length - visibleStart - visibleEnd))}${text.slice(-visibleEnd)}`;
}

function lingxingConfigStatus() {
  const appKey = process.env.LINGXING_APP_KEY || process.env.LINGXING_APP_ID || '';
  return {
    base_url: LINGXING_OPENAPI_BASE,
    endpoint_path: LINGXING_AMAZON_ADS_PATH,
    app_id_masked: maskSecret(appKey, 3, 2),
    has_app_id: Boolean(appKey),
    has_app_secret: Boolean(process.env.LINGXING_APP_SECRET),
    has_access_token: Boolean(process.env.LINGXING_ACCESS_TOKEN),
    ready: Boolean(appKey && process.env.LINGXING_APP_SECRET && process.env.LINGXING_ACCESS_TOKEN && LINGXING_AMAZON_ADS_PATH),
  };
}

function stableJson(value) {
  if (value === null || value === undefined) return '';
  if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`;
  if (typeof value === 'object') {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stableJson(value[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

function aesEcbEncryptUpperMd5(md5Text, appKey) {
  let key = Buffer.from(String(appKey || ''), 'utf8');
  if (![16, 24, 32].includes(key.length)) {
    key = crypto.createHash('md5').update(String(appKey || '')).digest();
  }
  const cipher = crypto.createCipheriv(`aes-${key.length * 8}-ecb`, key, null);
  cipher.setAutoPadding(true);
  return Buffer.concat([cipher.update(md5Text, 'utf8'), cipher.final()]).toString('base64');
}

function buildLingxingSignedBody(paramsJson = {}) {
  const appKey = process.env.LINGXING_APP_KEY || process.env.LINGXING_APP_ID || '';
  const timestamp = Math.floor(Date.now() / 1000);
  const baseParams = {
    access_token: process.env.LINGXING_ACCESS_TOKEN || '',
    app_key: appKey,
    timestamp,
  };
  const businessParams = paramsJson && typeof paramsJson === 'object' ? paramsJson : {};
  const signParams = { ...businessParams, ...baseParams };
  const signText = Object.keys(signParams)
    .filter((key) => signParams[key] !== undefined && signParams[key] !== null && signParams[key] !== '')
    .sort()
    .map((key) => {
      const value = typeof signParams[key] === 'object' ? stableJson(signParams[key]) : String(signParams[key]);
      return `${key}=${value}`;
    })
    .join('&');
  const md5Text = crypto.createHash('md5').update(signText, 'utf8').digest('hex').toUpperCase();

  return {
    ...businessParams,
    ...baseParams,
    sign: aesEcbEncryptUpperMd5(md5Text, appKey),
  };
}

function normalizeLingxingAdsPayload(payload) {
  const sourceRows = Array.isArray(payload?.data?.list)
    ? payload.data.list
    : Array.isArray(payload?.data?.rows)
      ? payload.data.rows
      : Array.isArray(payload?.data)
        ? payload.data
        : Array.isArray(payload?.list)
          ? payload.list
          : [];

  const rows = sourceRows.slice(0, 200).map((row) => {
    const spend = Number(row.spend ?? row.cost ?? row.ad_cost ?? row.cost_amount ?? 0);
    const sales = Number(row.sales ?? row.ad_sales ?? row.sale_amount ?? row.order_amount ?? 0);
    const impressions = Number(row.impressions ?? row.exposure ?? row.show_count ?? 0);
    const clicks = Number(row.clicks ?? row.click_count ?? 0);
    const acos = row.acos ?? (sales > 0 ? (spend / sales) * 100 : null);
    return {
      campaign_name: row.campaign_name || row.campaignName || row.name || row.ad_name || '-',
      shop_name: row.shop_name || row.shopName || row.store_name || row.sid_name || '-',
      marketplace: row.marketplace || row.marketplace_name || row.country || '-',
      spend,
      sales,
      impressions,
      clicks,
      acos: acos === null || acos === undefined || acos === '' ? null : Number(acos),
      status: row.status || row.state || row.campaign_status || '-',
    };
  });

  const summary = rows.reduce((acc, row) => {
    acc.spend += row.spend;
    acc.sales += row.sales;
    acc.impressions += row.impressions;
    acc.clicks += row.clicks;
    return acc;
  }, { spend: 0, sales: 0, impressions: 0, clicks: 0 });
  summary.acos = summary.sales > 0 ? (summary.spend / summary.sales) * 100 : null;

  return { summary, rows, raw_count: sourceRows.length };
}

async function requestLingxingAmazonAds({ startDate, endDate }) {
  const config = lingxingConfigStatus();
  if (!config.ready) {
    return {
      configured: false,
      config,
      summary: { spend: 0, sales: 0, impressions: 0, clicks: 0, acos: null },
      rows: [],
      message: '请先在 .env 配置 LINGXING_APP_ID、LINGXING_APP_SECRET 和 LINGXING_AMAZON_ADS_PATH',
    };
  }

  const target = new URL(LINGXING_AMAZON_ADS_PATH, LINGXING_OPENAPI_BASE);
  const body = buildLingxingSignedBody({
    start_date: startDate,
    end_date: endDate,
  });

  const headers = {
    'Content-Type': 'application/json',
    Accept: 'application/json',
  };

  const response = await fetch(target, {
    method: process.env.LINGXING_AMAZON_ADS_METHOD || 'POST',
    headers,
    body: JSON.stringify(body),
  });
  const text = await response.text();
  let payload = {};
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    payload = { message: text };
  }

  if (!response.ok) {
    const message = payload?.message || payload?.msg || `领星接口返回 ${response.status}`;
    const error = new Error(message);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }

  return {
    configured: true,
    config,
    source: target.toString(),
    ...normalizeLingxingAdsPayload(payload),
  };
}

app.disable('x-powered-by');
app.use(express.json({ limit: '30mb' }));
app.get('/healthz', (req, res) => {
  res.setHeader('Cache-Control', 'no-store');
  res.json({ ok: true });
});
productTestApp.getCurrentUser = getSessionUser;
tkApp.getCurrentUser = getSessionUser;
app.use('/tk', tkApp);
app.use('/product-test', productTestApp);
const logisticsProgress = createLogisticsProgress({ getSessionUser, sendError });
app.use('/logistics-fill', logisticsProgress.fillRouter);
app.use('/logistics-progress', logisticsProgress.progressRouter);
app.use('/aba-data', abaDataApp);
app.use('/tk-trend', tkTrendApp);
app.use('/ai-draw', aiImageApp);
app.use('/ai-video', express.static(AI_VIDEO_DIR, { index: 'index.html' }));
app.use('/inventory', inventoryShipmentApp);

// AI video library API. Binary uploads are streamed to disk; metadata stays in a
// small JSON store so the prototype does not mix media files into Git or PostgreSQL.
app.get('/api/ai-video/library', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  res.json(await readAiVideoStore());
});

app.post('/api/ai-video/folders', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = ['video', 'music', 'products'].includes(req.body.type) ? req.body.type : 'video';
  const name = String(req.body.name || '').trim();
  if (!name || name.length > 100) return sendError(res, 400, '文件夹名称不正确');
  const store = await readAiVideoStore();
  if (store.folders[type].includes(name)) return sendError(res, 409, '文件夹已存在');
  store.folders[type].push(name);
  if (type === 'products') store.products[name] ||= [];
  await writeAiVideoStore(store);
  res.json({ ok: true, name });
});

app.delete('/api/ai-video/folders/:type/:name', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = ['video', 'music'].includes(req.params.type) ? req.params.type : null;
  const name = String(req.params.name || '').trim();
  if (!type || !name || name === '未分类') return sendError(res, 400, '文件夹不允许删除');
  const store = await readAiVideoStore();
  const folderIndex = store.folders[type].indexOf(name);
  if (folderIndex < 0) return sendError(res, 404, '文件夹不存在');
  if (store.materials[type].some((item) => item.folder === name)) {
    return sendError(res, 409, '文件夹不为空，请先移动或删除其中素材');
  }
  store.folders[type].splice(folderIndex, 1);
  await writeAiVideoStore(store);
  res.json({ ok: true, name });
});

app.post('/api/ai-video/tags/:type', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = ['video', 'music'].includes(req.params.type) ? req.params.type : null;
  const name = String(req.body.name || '').trim();
  const oldName = String(req.body.oldName || '').trim();
  if (!type || !name || name.length > 30) return sendError(res, 400, '标签名称不正确');
  const store = await readAiVideoStore();
  if (store.tags[type].includes(name) && name !== oldName) return sendError(res, 409, '标签已存在');
  if (oldName) {
    const index = store.tags[type].indexOf(oldName);
    if (index < 0) return sendError(res, 404, '原标签不存在');
    store.tags[type][index] = name;
    store.materials[type].forEach((item) => { if (item.tag === oldName) item.tag = name; });
  } else {
    store.tags[type].push(name);
  }
  await writeAiVideoStore(store);
  res.json({ ok: true, tags: store.tags[type] });
});

app.delete('/api/ai-video/tags/:type/:name', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = ['video', 'music'].includes(req.params.type) ? req.params.type : null;
  const name = String(req.params.name || '').trim();
  if (!type || !name) return sendError(res, 400, '标签不正确');
  const store = await readAiVideoStore();
  const index = store.tags[type].indexOf(name);
  if (index < 0) return sendError(res, 404, '标签不存在');
  store.tags[type].splice(index, 1);
  store.materials[type].forEach((item) => { if (item.tag === name) item.tag = ''; });
  await writeAiVideoStore(store);
  res.json({ ok: true, tags: store.tags[type] });
});

app.post('/api/ai-video/materials/:type/upload', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = req.params.type;
  if (!['video', 'music'].includes(type)) return sendError(res, 400, '素材类型不正确');
  const contentLength = Number(req.headers['content-length'] || 0);
  const maxBytes = type === 'video' ? 200 * 1024 * 1024 : 30 * 1024 * 1024;
  if (contentLength > maxBytes) return sendError(res, 413, '文件超过大小限制');

  const id = crypto.randomUUID();
  const originalFileName = decodeAiVideoHeader(req.headers['x-file-name'], 'upload.bin');
  const fileName = safeFileName(originalFileName);
  const providedName = decodeAiVideoHeader(req.headers['x-material-name'] || req.headers['x-display-name'], '');
  const folder = decodeAiVideoHeader(req.headers['x-folder'], '未分类').trim() || '未分类';
  const tag = decodeAiVideoHeader(req.headers['x-tag']).trim();
  const dir = path.join(AI_VIDEO_UPLOAD_DIR, type);
  const target = path.join(dir, `${id}-${fileName}`);
  await fsp.mkdir(dir, { recursive: true });
  let bytes = 0;
  req.on('data', (chunk) => { bytes += chunk.length; });
  try {
    await pipeline(req, fs.createWriteStream(target, { flags: 'wx' }));
    if (bytes > maxBytes) {
      await fsp.rm(target, { force: true });
      return sendError(res, 413, '文件超过大小限制');
    }
    const store = await readAiVideoStore();
    const material = {
      id,
      name: displayNameFromUpload({ originalFileName, providedName }),
      file_name: `${id}-${fileName}`,
      type,
      folder: folder !== '未分类' ? folder : null,
      tag,
      url: `/api/ai-video/files/${type}/${encodeURIComponent(`${id}-${fileName}`)}`,
      size: bytes,
      created_at: new Date().toISOString(),
    };
    store.materials[type].push(material);
    if (folder !== '未分类' && !store.folders[type].includes(folder)) store.folders[type].push(folder);
    await writeAiVideoStore(store);
    res.status(201).json({ ok: true, material });
  } catch (error) {
    await fsp.rm(target, { force: true });
    throw error;
  }
});

app.get('/api/ai-video/files/:type/:file', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return res.sendStatus(401);
  const type = req.params.type;
  if (!['video', 'music'].includes(type)) return res.sendStatus(404);
  const file = path.basename(req.params.file);
  const target = path.join(AI_VIDEO_UPLOAD_DIR, type, file);
  if (!fs.existsSync(target)) return res.sendStatus(404);
  res.sendFile(target);
});

app.delete('/api/ai-video/materials/:type/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = req.params.type;
  const store = await readAiVideoStore();
  const index = store.materials[type]?.findIndex((item) => item.id === req.params.id);
  if (index === undefined || index < 0) return sendError(res, 404, '素材不存在');
  const [material] = store.materials[type].splice(index, 1);
  await fsp.rm(path.join(AI_VIDEO_UPLOAD_DIR, type, path.basename(decodeURIComponent(material.url.split('/').pop()))), { force: true });
  await writeAiVideoStore(store);
  res.json({ ok: true });
});

async function updateAiVideoMaterial(req, res) {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const type = ['video', 'music'].includes(req.params.type) ? req.params.type : null;
  if (!type) return sendError(res, 400, '素材类型不正确');
  const store = await readAiVideoStore();
  const list = store.materials[type] || [];
  const index = list.findIndex((item) => item.id === req.params.id);
  if (index < 0) return sendError(res, 404, '素材不存在');
  try {
    const updated = applyMaterialUpdate(list[index], req.body || {});
    list[index] = updated;
    if (updated.tag && !store.tags[type].includes(updated.tag)) store.tags[type].push(updated.tag);
    await writeAiVideoStore(store);
    res.json({ ok: true, material: updated, tags: store.tags[type] });
  } catch (error) {
    if (error.statusCode) return sendError(res, error.statusCode, error.message);
    throw error;
  }
}

app.patch('/api/ai-video/materials/:type/:id', updateAiVideoMaterial);
app.put('/api/ai-video/materials/:type/:id', updateAiVideoMaterial);

app.post('/api/ai-video/copy-fission', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const sourceCopy = String(req.body.sourceCopy || '').trim();
  const requirements = String(req.body.requirements || '').trim();
  const style = String(req.body.style || '短视频口语化带货风格').trim();
  const count = Math.min(10, Math.max(1, Number.parseInt(req.body.count, 10) || 3));
  if (!sourceCopy) return sendError(res, 400, '请输入原始文案');
  const textConfig = getAiTextModelConfig();
  if (!textConfig.apiKey) return sendError(res, 503, describeMissingAiTextModelConfig());
  try {
    const OpenAI = require('openai');
    const client = new OpenAI({ apiKey: textConfig.apiKey, baseURL: textConfig.baseURL || undefined });
    const models = textConfig.models;
    let completion;
    let model = textConfig.configuredModel;
    let lastError;
    for (const candidate of models) {
      try {
        completion = await client.chat.completions.create({
          model: candidate,
          temperature: 0.85,
          response_format: { type: 'json_object' },
          messages: [
            { role: 'system', content: '你是短视频电商文案专家。只输出 JSON，格式为 {"copies":["文案1"]}。每条文案独立完整，不要编号、不要解释。' },
            { role: 'user', content: `请根据以下内容生成 ${count} 条差异化短视频文案。\n原始文案：${sourceCopy}\n文案要求：${requirements || '突出卖点，真实合规'}\n表达风格：${style}` },
          ],
        });
        model = candidate;
        break;
      } catch (error) {
        lastError = error;
        const status = Number(error.status || error.statusCode || 0);
        if (![400, 404, 429, 500, 502, 503].includes(status)) throw error;
      }
    }
    if (!completion) throw lastError || new Error('找不到文案模型接口');
    const raw = completion.choices?.[0]?.message?.content || '{}';
    const parsed = JSON.parse(raw);
    const copies = Array.isArray(parsed.copies) ? parsed.copies.map((item) => String(item).trim()).filter(Boolean).slice(0, count) : [];
    if (!copies.length) return sendError(res, 502, '文案模型没有返回有效结果');
    res.json({ copies, model });
  } catch (error) {
    console.error('AI video copy fission failed', error);
    const status = Number(error.status || error.statusCode || 0);
    const message = describeCopyFissionError(error, textConfig);
    sendError(res, status === 401 || status === 403 ? 502 : status === 429 ? 429 : 502, message);
  }
});

function describeAiVideoMaterial(item) {
  const absPath = aiVideoMaterialPath(item);
  return {
    id: String(item.id),
    path: absPath,
    name: item.name || '',
    file_name: item.file_name || item.name || '',
    tags: item.tag || item.tags || [],
    folder: item.folder || '',
  };
}

app.post('/api/ai-video/mix-preview', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const copies = Array.isArray(req.body.copies) ? req.body.copies.map((item) => String(item).trim()).filter(Boolean) : [];
  const videoIds = Array.isArray(req.body.videoIds) ? req.body.videoIds.map(String) : [];
  const musicMode = req.body.musicMode === 'auto' ? 'auto' : 'manual';
  const subtitleRepair = ['auto', 'none'].includes(req.body.subtitleRepair) ? req.body.subtitleRepair : 'auto';
  const narration = aiVideoMixEngine.normalizeNarration(req.body.narration, req.body.narrationVoice);
  const musicIds = Array.isArray(req.body.musicIds) ? req.body.musicIds.map(String) : [];
  const duration = Math.min(300, Math.max(3, Number(req.body.duration) || 15));
  const themes = Array.isArray(req.body.themes) ? req.body.themes.map((item) => String(item || '')) : [];
  const shotPlans = Array.isArray(req.body.shotPlans) ? req.body.shotPlans : (Array.isArray(req.body.shot_plans) ? req.body.shot_plans : []);
  if (!copies.length || !videoIds.length) return sendError(res, 400, '文案和视频素材不能为空');
  const store = await readAiVideoStore();
  const videos = store.materials.video.filter((item) => videoIds.includes(String(item.id))).map(describeAiVideoMaterial);
  const musics = store.materials.music.filter((item) => musicIds.includes(String(item.id))).map(describeAiVideoMaterial);
  const allMusic = (store.materials.music || []).map(describeAiVideoMaterial).filter((item) => item.path);
  if (!videos.length || videos.some((item) => !item.path)) return sendError(res, 400, '所选视频必须是已上传到服务器的真实文件');
  if (musicMode !== 'auto' && (!musics.length || musics.some((item) => !item.path))) return sendError(res, 400, '所选音乐必须是已上传到服务器的真实文件');
  if (musicMode === 'auto' && !allMusic.length) return sendError(res, 400, '音乐素材库没有可匹配的音乐');
  const previewId = crypto.randomUUID();
  const workDir = path.join(AI_VIDEO_DATA_DIR, 'tmp', 'preview-' + previewId);
  const tempOutDir = path.join(workDir, 'out');
  try {
    await fsp.mkdir(workDir, { recursive: true });
    await fsp.mkdir(tempOutDir, { recursive: true });
    const payload = aiVideoMixEngine.buildJobPayload({
      copies,
      videos,
      music: musicMode === 'auto' ? allMusic : musics,
      musicMode,
      duration,
      subtitleRepair,
      narration,
      themes,
      shotPlans,
      planOnly: true,
      workDir,
      outputDir: tempOutDir,
    });
    const manifest = await aiVideoMixEngine.runMixEngine(payload, {});
    const plans = manifest.plan_preview || [];
    res.json({ ok: true, plans, plan_preview: plans });
  } catch (error) {
    sendError(res, 500, error.message || '镜头表生成失败');
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
});

app.post('/api/ai-video/mix-jobs', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const copies = Array.isArray(req.body.copies) ? req.body.copies.map((item) => String(item).trim()).filter(Boolean) : [];
  const videoIds = Array.isArray(req.body.videoIds) ? req.body.videoIds.map(String) : [];
  const musicMode = req.body.musicMode === 'auto' ? 'auto' : 'manual';
  const subtitleRepair = ['auto', 'none'].includes(req.body.subtitleRepair) ? req.body.subtitleRepair : 'auto';
  const narration = aiVideoMixEngine.normalizeNarration(req.body.narration, req.body.narrationVoice);
  const musicIds = Array.isArray(req.body.musicIds) ? req.body.musicIds.map(String) : [];
  const duration = Math.min(300, Math.max(3, Number(req.body.duration) || 15));
  if (!copies.length || !videoIds.length) return sendError(res, 400, '文案和视频素材不能为空');
  const store = await readAiVideoStore();
  const videos = store.materials.video.filter((item) => videoIds.includes(String(item.id))).map(describeAiVideoMaterial);
  const musics = store.materials.music.filter((item) => musicIds.includes(String(item.id))).map(describeAiVideoMaterial);
  const allMusic = (store.materials.music || []).map(describeAiVideoMaterial).filter((item) => item.path);
  if (!videos.length || videos.some((item) => !item.path)) return sendError(res, 400, '所选视频必须是已上传到服务器的真实文件');
  if (musics.some((item) => !item.path)) return sendError(res, 400, '所选音乐必须是已上传到服务器的真实文件');
  if (musicMode === 'auto' && !allMusic.length) return sendError(res, 400, '音乐素材库没有可匹配的音乐');

  const jobId = crypto.randomUUID();
  const selectedMusicIds = musics.map((item) => String(item.id));
  const themes = Array.isArray(req.body.themes) ? req.body.themes.map((item) => String(item || '')) : [];
  const shotPlans = Array.isArray(req.body.shotPlans) ? req.body.shotPlans : (Array.isArray(req.body.shot_plans) ? req.body.shot_plans : []);
  const copyIndices = Array.isArray(req.body.copyIndices) ? req.body.copyIndices.map(Number).filter((n) => Number.isFinite(n))
    : (Array.isArray(req.body.copy_indices) ? req.body.copy_indices.map(Number).filter((n) => Number.isFinite(n)) : null);
  const job = {
    id: jobId, status: 'queued', progress: 0, message: '任务已创建，等待开始渲染…',
    copies, videoIds, musicIds: selectedMusicIds, musicMode, subtitleRepair, narration, duration,
    themes, shotPlans, copyIndices,
    results: [], created_at: new Date().toISOString(),
  };
  store.jobs[jobId] = job;
  await writeAiVideoStore(store);
  const musicForEngine = musicMode === 'auto' ? allMusic : musics;
  setImmediate(() => runMixJob(jobId, videos, musicForEngine).catch((error) => console.error('AI video mix job failed', error)));
  res.status(202).json({ jobId });
});

async function runMixJob(jobId, videoItems, musicItems) {
  const store = await readAiVideoStore();
  const job = store.jobs[jobId];
  if (!job) return;
  let persist = Promise.resolve();
  const setJob = (values) => {
    persist = persist.then(async () => {
      const latest = await readAiVideoStore();
      latest.jobs[jobId] = { ...latest.jobs[jobId], ...values };
      await writeAiVideoStore(latest);
    }).catch((error) => console.error('AI video mix job persist failed', error));
    return persist;
  };
  const workDir = path.join(AI_VIDEO_DATA_DIR, 'tmp', jobId);
  const tempOutDir = path.join(workDir, 'out');
  try {
    await fsp.mkdir(workDir, { recursive: true });
    await fsp.mkdir(tempOutDir, { recursive: true });
    await fsp.mkdir(AI_VIDEO_OUTPUT_DIR, { recursive: true });
    await setJob({ status: 'running', progress: 1, message: '正在启动混剪引擎…', error: '' });
    const payload = aiVideoMixEngine.buildJobPayload({
      copies: job.copies,
      videos: videoItems,
      music: musicItems,
      musicMode: job.musicMode,
      duration: job.duration,
      subtitleRepair: job.subtitleRepair,
      narration: job.narration,
      themes: job.themes || [],
      shotPlans: job.shotPlans || [],
      copyIndices: job.copyIndices,
      workDir,
      outputDir: tempOutDir,
    });
    const manifest = await aiVideoMixEngine.runMixEngine(payload, {
      onProgress: (snap) => {
        setJob({
          status: 'running',
          progress: Math.min(99, Number(snap.progress) || 10),
          message: snap.message || '正在混剪…',
        });
      },
    });
    const results = aiVideoMixEngine.publishResultFiles(manifest, {
      outputDir: AI_VIDEO_OUTPUT_DIR,
      jobId,
      publicPrefix: '/api/ai-video/products/file/',
    });
    await setJob({ status: 'completed', progress: 100, message: '视频已生成', error: '', results, completed_at: new Date().toISOString() });
  } catch (error) {
    await setJob({ status: 'failed', progress: 100, message: '混剪失败', error: error.message || '视频生成失败', results: [] });
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

app.get('/api/ai-video/mix-jobs/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const store = await readAiVideoStore();
  const job = store.jobs[req.params.id];
  if (!job) return sendError(res, 404, '任务不存在');
  res.json(job);
});

app.post('/api/ai-video/products/:folder', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const folder = String(req.params.folder || '').trim();
  const result = req.body.result;
  if (!folder || !result?.id) return sendError(res, 400, '成品信息不完整');
  const store = await readAiVideoStore();
  store.folders.products ||= [];
  if (!store.folders.products.includes(folder)) store.folders.products.push(folder);
  store.products[folder] ||= [];
  if (!store.products[folder].some((item) => item.id === result.id)) {
    store.products[folder].push({ ...result, saved_at: new Date().toISOString() });
  }
  await writeAiVideoStore(store);
  res.status(201).json({ ok: true, product: result });
});

app.delete('/api/ai-video/products/:folder/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const folder = String(req.params.folder || '').trim();
  const id = String(req.params.id || '').trim();
  if (!folder || !id) return sendError(res, 400, '成品信息不完整');
  const store = await readAiVideoStore();
  const list = store.products?.[folder];
  if (!Array.isArray(list)) return sendError(res, 404, '成品不存在');
  const index = list.findIndex((item) => String(item.id) === id);
  if (index < 0) return sendError(res, 404, '成品不存在');
  const [product] = list.splice(index, 1);
  const storedName = aiVideoProductStoredName(product);
  const stillUsed = Object.values(store.products || {}).some((items) =>
    (items || []).some((item) => aiVideoProductStoredName(item) === storedName)
  );
  if (storedName && !stillUsed) {
    const target = aiVideoProductFilePath(product);
    if (target) await fsp.rm(target, { force: true });
  }
  await writeAiVideoStore(store);
  res.json({ ok: true });
});

app.get('/api/ai-video/products/file/:file', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return res.sendStatus(401);
  const file = path.basename(req.params.file);
  const target = path.join(AI_VIDEO_OUTPUT_DIR, file);
  if (!fs.existsSync(target)) return res.sendStatus(404);
  if (req.query.download === '1') {
    res.setHeader('Content-Disposition', `attachment; filename="${file}"`);
  }
  res.sendFile(target);
});

const INVENTORY_DETAIL_ORIGIN = 'http://47.110.59.28:5174';
const INVENTORY_DETAIL_API_ORIGIN = 'http://47.110.59.28:8081';
const INVENTORY_DETAIL_FALLBACK_CSS = `
:root {
  --background: #ffffff;
  --foreground: #111827;
  --card: #ffffff;
  --card-foreground: #111827;
  --surface: #f8fafc;
  --muted: #f3f4f6;
  --muted-foreground: #6b7280;
  --accent: #eef2ff;
  --accent-foreground: #1e3a8a;
  --border: #e5e7eb;
  --primary: #111827;
  --destructive: #dc2626;
  --chart-1: #2563eb;
  --chart-2: #4f46e5;
  --chart-3: #0891b2;
  --chart-4: #059669;
  --chart-5: #7c3aed;
}
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; font-family: Arial, "Microsoft YaHei", sans-serif; color: var(--foreground); background: var(--background); }
a { color: inherit; text-decoration: none; }
svg { display: block; flex-shrink: 0; }
button, input, select { font: inherit; }
.flex { display: flex; }
.grid { display: grid; }
.hidden { display: none; }
.inline-flex { display: inline-flex; }
.h-screen { height: 100vh; }
.h-full { height: 100%; }
.h-4 { height: 1rem; }
.h-8 { height: 2rem; }
.h-9 { height: 2.25rem; }
.h-11 { height: 2.75rem; }
.w-full { width: 100%; }
.w-48 { width: 12rem; }
.w-\\[340px\\] { width: 340px; }
.min-h-0 { min-height: 0; }
.min-w-0 { min-width: 0; }
.min-w-\\[1110px\\] { min-width: 1110px; }
.flex-1 { flex: 1 1 0%; }
.shrink-0 { flex-shrink: 0; }
.flex-col { flex-direction: column; }
.flex-wrap { flex-wrap: wrap; }
.items-center { align-items: center; }
.items-baseline { align-items: baseline; }
.justify-between { justify-content: space-between; }
.justify-center { justify-content: center; }
.gap-1 { gap: .25rem; }
.gap-2 { gap: .5rem; }
.gap-3 { gap: .75rem; }
.gap-4 { gap: 1rem; }
.gap-x-3 { column-gap: .75rem; }
.gap-y-1 { row-gap: .25rem; }
.overflow-hidden { overflow: hidden; }
.overflow-auto { overflow: auto; }
.overflow-x-auto { overflow-x: auto; }
.whitespace-nowrap { white-space: nowrap; }
.truncate { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sticky { position: sticky; }
.top-0 { top: 0; }
.z-20 { z-index: 20; }
.p-0 { padding: 0; }
.p-2 { padding: .5rem; }
.p-4 { padding: 1rem; }
.px-3 { padding-left: .75rem; padding-right: .75rem; }
.px-4 { padding-left: 1rem; padding-right: 1rem; }
.px-5 { padding-left: 1.25rem; padding-right: 1.25rem; }
.py-0 { padding-top: 0; padding-bottom: 0; }
.py-2 { padding-top: .5rem; padding-bottom: .5rem; }
.py-3 { padding-top: .75rem; padding-bottom: .75rem; }
.py-4 { padding-top: 1rem; padding-bottom: 1rem; }
.mt-1 { margin-top: .25rem; }
.mt-4 { margin-top: 1rem; }
.border { border: 1px solid var(--border); }
.border-r { border-right: 1px solid var(--border); }
.border-b { border-bottom: 1px solid var(--border); }
.border-t { border-top: 1px solid var(--border); }
.border-b-0 { border-bottom-width: 0; }
.rounded-md { border-radius: .5rem; }
.rounded-lg { border-radius: .625rem; }
.rounded-xl { border-radius: .75rem; }
.bg-surface { background: var(--surface); }
.bg-card { background: var(--card); }
.bg-muted { background: var(--muted); }
.bg-muted\\/50 { background: rgba(243, 244, 246, .5); }
.bg-accent { background: var(--accent); }
.text-foreground { color: var(--foreground); }
.text-card-foreground { color: var(--card-foreground); }
.text-muted-foreground { color: var(--muted-foreground); }
.text-accent-foreground { color: var(--accent-foreground); }
.text-primary { color: var(--primary); }
.text-xs { font-size: .75rem; line-height: 1rem; }
.text-sm { font-size: .875rem; line-height: 1.25rem; }
.text-base { font-size: 1rem; line-height: 1.5rem; }
.text-xl { font-size: 1.25rem; line-height: 1.75rem; }
.font-medium { font-weight: 500; }
.font-semibold { font-weight: 600; }
.tabular-nums { font-variant-numeric: tabular-nums; }
.table-fixed { table-layout: fixed; }
.border-separate { border-collapse: separate; }
.border-spacing-0 { border-spacing: 0; }
.text-center { text-align: center; }
.cursor-pointer { cursor: pointer; }
.transition-colors { transition: color .15s ease, background-color .15s ease, border-color .15s ease; }
.shadow-sm { box-shadow: 0 1px 2px rgba(15, 23, 42, .06); }
.shadow-\\[0_1px_0_var\\(--border\\)\\] { box-shadow: 0 1px 0 var(--border); }
.size-4 { width: 1rem; height: 1rem; }
.size-6 { width: 1.5rem; height: 1.5rem; }
.size-9 { width: 2.25rem; height: 2.25rem; }
.bg-chart-1\\/10 { background: rgba(37, 99, 235, .1); }
.bg-chart-2\\/10 { background: rgba(79, 70, 229, .1); }
.bg-chart-3\\/10 { background: rgba(8, 145, 178, .1); }
.bg-chart-4\\/10 { background: rgba(5, 150, 105, .1); }
.bg-chart-5\\/10 { background: rgba(124, 58, 237, .1); }
.border-chart-1\\/20 { border-color: rgba(37, 99, 235, .2); }
.border-chart-2\\/20 { border-color: rgba(79, 70, 229, .2); }
.border-chart-3\\/20 { border-color: rgba(8, 145, 178, .2); }
.border-chart-4\\/20 { border-color: rgba(5, 150, 105, .2); }
.border-chart-5\\/20 { border-color: rgba(124, 58, 237, .2); }
.grid-flow-col { grid-auto-flow: column; }
.auto-cols-\\[minmax\\(172px\\,1fr\\)\\] { grid-auto-columns: minmax(172px, 1fr); }
[data-slot="card"], .overflow-hidden.rounded-xl.border.bg-card { border: 1px solid var(--border); border-radius: .75rem; background: var(--card); }
body > .flex.h-screen > aside { display: none !important; }
body > .flex.h-screen > main { width: 100% !important; flex: 1 1 100% !important; }
table { width: 100%; border-collapse: separate; border-spacing: 0; }
th, td { border-bottom: 1px solid var(--border); vertical-align: middle; }
thead th { background: var(--muted); color: var(--muted-foreground); }
button { border: 1px solid var(--border); border-radius: .5rem; background: #fff; padding: .35rem .65rem; cursor: pointer; }
input { border: 1px solid var(--border); border-radius: .5rem; padding: .35rem .65rem; }
`;

function rewriteInventoryDetailText(text) {
  return text
    .replaceAll('/_next/', '/inventory-detail-proxy/_next/')
    .replaceAll('href="/inventory"', 'href="/inventory-detail-proxy/inventory"')
    .replaceAll('href="/aba"', 'href="/aba-data-proxy/aba"')
    .replaceAll('href="/advertising"', 'href="http://47.110.59.28:5174/advertising"')
    .replaceAll(
      '"".concat(window.location.protocol,"//").concat(window.location.hostname,":8081")',
      'window.location.origin+"/inventory-detail-api"',
    );
}

function rewriteAbaDataText(text) {
  return text
    .replaceAll('/_next/', '/aba-data-proxy/_next/')
    .replaceAll('href="/inventory"', 'href="/inventory-detail-proxy/inventory"')
    .replaceAll('href="/aba"', 'href="/aba-data-proxy/aba"')
    .replaceAll('href="/advertising"', 'href="http://47.110.59.28:5174/advertising"')
    .replaceAll(
      '"".concat(window.location.protocol,"//").concat(window.location.hostname,":8081")',
      'window.location.origin+"/inventory-detail-api"',
    );
}

app.get('/inventory-detail-proxy/*', async (req, res) => {
  try {
    const targetPath = `/${req.params[0] || ''}`;
    const targetUrl = new URL(targetPath, INVENTORY_DETAIL_ORIGIN);
    targetUrl.search = req.originalUrl.includes('?') ? req.originalUrl.slice(req.originalUrl.indexOf('?')) : '';
    const response = await fetch(targetUrl, {
      headers: {
        accept: req.headers.accept || '*/*',
        'user-agent': req.headers['user-agent'] || 'agimia-erp-shell',
      },
    });
    const contentType = response.headers.get('content-type') || 'application/octet-stream';
    res.status(response.status);
    res.setHeader('Cache-Control', contentType.includes('text/html') ? 'no-store' : 'public, max-age=600');
    res.setHeader('Content-Type', contentType);
    const buffer = Buffer.from(await response.arrayBuffer());
    if (contentType.includes('javascript')) {
      res.send(rewriteInventoryDetailText(buffer.toString('utf8')));
      return;
    }
    if (!contentType.includes('text/html')) {
      res.send(buffer);
      return;
    }
    let html = rewriteInventoryDetailText(buffer.toString('utf8'));
    const cssLinks = [...html.matchAll(/<link rel="stylesheet" href="([^"]+)"[^>]*>/g)];
    for (const match of cssLinks) {
      const cssPath = match[1].replace('/inventory-detail-proxy', '');
      const cssUrl = new URL(cssPath, INVENTORY_DETAIL_ORIGIN);
      const cssResponse = await fetch(cssUrl);
      if (!cssResponse.ok) continue;
      const cssText = (await cssResponse.text()).replaceAll('</style', '<\\/style');
      html = html.replace(match[0], `<style data-inventory-proxy-css>${cssText}</style>`);
    }
    html = html.replace('</head>', `<style data-inventory-proxy-fallback>${INVENTORY_DETAIL_FALLBACK_CSS}</style></head>`);
    res.send(html);
  } catch (error) {
    res.status(502).send(`库存明细加载失败：${error.message || '代理请求失败'}`);
  }
});

app.get('/aba-data-proxy/*', async (req, res) => {
  try {
    const targetPath = `/${req.params[0] || ''}`;
    const targetUrl = new URL(targetPath, INVENTORY_DETAIL_ORIGIN);
    targetUrl.search = req.originalUrl.includes('?') ? req.originalUrl.slice(req.originalUrl.indexOf('?')) : '';
    const response = await fetch(targetUrl, {
      headers: {
        accept: req.headers.accept || '*/*',
        'user-agent': req.headers['user-agent'] || 'agimia-erp-shell',
      },
    });
    const contentType = response.headers.get('content-type') || 'application/octet-stream';
    res.status(response.status);
    res.setHeader('Cache-Control', contentType.includes('text/html') ? 'no-store' : 'public, max-age=600');
    res.setHeader('Content-Type', contentType);
    const buffer = Buffer.from(await response.arrayBuffer());
    if (contentType.includes('javascript')) {
      res.send(rewriteAbaDataText(buffer.toString('utf8')));
      return;
    }
    if (!contentType.includes('text/html')) {
      res.send(buffer);
      return;
    }
    let html = rewriteAbaDataText(buffer.toString('utf8'));
    const cssLinks = [...html.matchAll(/<link rel="stylesheet" href="([^"]+)"[^>]*>/g)];
    for (const match of cssLinks) {
      const cssPath = match[1].replace('/aba-data-proxy', '');
      const cssUrl = new URL(cssPath, INVENTORY_DETAIL_ORIGIN);
      const cssResponse = await fetch(cssUrl);
      if (!cssResponse.ok) continue;
      const cssText = (await cssResponse.text()).replaceAll('</style', '<\\/style');
      html = html.replace(match[0], `<style data-aba-proxy-css>${cssText}</style>${match[0]}`);
    }
    res.send(html);
  } catch (error) {
    res.status(502).send(`ABA 数据加载失败：${error.message || '代理请求失败'}`);
  }
});

app.all('/inventory-detail-api/*', async (req, res) => {
  try {
    const targetUrl = new URL(`/${req.params[0] || ''}`, INVENTORY_DETAIL_API_ORIGIN);
    targetUrl.search = req.originalUrl.includes('?') ? req.originalUrl.slice(req.originalUrl.indexOf('?')) : '';
    const response = await fetch(targetUrl, {
      method: req.method,
      headers: {
        accept: req.headers.accept || '*/*',
        'content-type': req.headers['content-type'] || 'application/json',
        'user-agent': req.headers['user-agent'] || 'agimia-erp-shell',
      },
      body: ['GET', 'HEAD'].includes(req.method) ? undefined : JSON.stringify(req.body || {}),
    });
    const contentType = response.headers.get('content-type') || 'application/octet-stream';
    res.status(response.status);
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Content-Type', contentType);
    res.send(Buffer.from(await response.arrayBuffer()));
  } catch (error) {
    res.status(502).json({ error: error.message || '库存明细接口代理失败' });
  }
});

app.get('/_next/*', async (req, res) => {
  try {
    const targetUrl = new URL(`/_next/${req.params[0] || ''}`, INVENTORY_DETAIL_ORIGIN);
    targetUrl.search = req.originalUrl.includes('?') ? req.originalUrl.slice(req.originalUrl.indexOf('?')) : '';
    const response = await fetch(targetUrl, {
      headers: {
        accept: req.headers.accept || '*/*',
        'user-agent': req.headers['user-agent'] || 'agimia-erp-shell',
      },
    });
    const contentType = response.headers.get('content-type') || 'application/octet-stream';
    res.status(response.status);
    res.setHeader('Cache-Control', 'public, max-age=600');
    res.setHeader('Content-Type', contentType);
    res.send(Buffer.from(await response.arrayBuffer()));
  } catch (error) {
    res.status(502).send(`库存明细资源加载失败：${error.message || '代理请求失败'}`);
  }
});

app.use(express.static(ROOT, {
  etag: true,
  lastModified: true,
  setHeaders(res, filePath) {
    if (/\.(?:png|jpg|jpeg|webp|gif|svg|ico|woff2?)$/i.test(filePath)) {
      res.setHeader('Cache-Control', 'public, max-age=604800, immutable');
      return;
    }
    if (/\.(?:js|css)$/i.test(filePath)) {
      res.setHeader('Cache-Control', 'no-cache');
      return;
    }
    res.setHeader('Cache-Control', 'no-cache');
  },
}));

app.post('/api/login', async (req, res) => {
  try {
    const name = String(req.body.name || '').trim();
    const password = String(req.body.password || '');
    if (!name || !password) return sendError(res, 400, '请选择成员并输入密码');

    const { rows } = await query(
      `SELECT id, name, role, team_group, password_salt, password_hash
       FROM users
       WHERE (name = $1 OR login_name = $1) AND status = 'active'`,
      [name]
    );
    const user = rows[0];
    if (!user) return sendError(res, 401, '账号或密码错误');

    if (hashPassword(password, user.password_salt) !== user.password_hash) {
      return sendError(res, 401, '账号或密码错误');
    }

    const token = crypto.randomUUID();
    const expiresAt = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000);
    await query(
      'INSERT INTO sessions (token, user_id, expires_at) VALUES ($1, $2, $3)',
      [token, user.id, expiresAt]
    );

    res.setHeader('Set-Cookie', `agi_session=${encodeURIComponent(token)}; HttpOnly; Path=/; SameSite=Lax`);
    res.json({ ok: true, user: { id: user.id, name: user.name, role: user.role, can_manage_team: canManageTeam(user) } });
  } catch (err) {
    console.error('login failed', err);
    sendError(res, 500, '登录服务异常');
  }
});

app.post('/api/logout', async (req, res) => {
  const token = parseCookies(req.headers.cookie || '').agi_session;
  if (token) await query('DELETE FROM sessions WHERE token = $1', [token]);
  res.setHeader('Set-Cookie', 'agi_session=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax');
  res.json({ ok: true });
});

app.get('/api/me', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  res.json({ user: { id: user.id, name: user.name, role: user.role, can_manage_team: canManageTeam(user) } });
});

app.get('/api/ai-draw/tasks', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const isAdmin = user.role === 'admin';
  const { rows } = await query(
    `SELECT
       t.id,
       t.task_name,
       t.submitter_id,
       u.name AS submitter_name,
       t.draft,
       t.created_at,
       t.updated_at
     FROM ai_image_tasks t
     JOIN users u ON u.id = t.submitter_id
     WHERE ($1::boolean OR t.submitter_id = $2)
     ORDER BY t.updated_at DESC, t.id DESC`,
    [isAdmin, user.id]
  );
  res.json({ is_admin: isAdmin, current_user: { id: user.id, name: user.name, role: user.role }, tasks: rows });
});

app.post('/api/ai-draw/tasks', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const taskName = String(req.body.task_name || '').trim();
  if (!taskName) return sendError(res, 400, '请输入任务名称');

  const { rows } = await query(
    `INSERT INTO ai_image_tasks (submitter_id, task_name, draft)
     VALUES ($1, $2, $3)
     RETURNING id, task_name, submitter_id, draft, created_at, updated_at`,
    [user.id, taskName, req.body.draft && typeof req.body.draft === 'object' ? req.body.draft : null]
  );
  res.json({ ok: true, task: { ...rows[0], submitter_name: user.name } });
});

app.patch('/api/ai-draw/tasks/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const id = Number(req.params.id);
  if (!id) return sendError(res, 400, '记录不存在');

  const hasTaskName = Object.prototype.hasOwnProperty.call(req.body, 'task_name');
  const hasDraft = Object.prototype.hasOwnProperty.call(req.body, 'draft');
  const taskName = hasTaskName ? String(req.body.task_name || '').trim() : null;
  if (hasTaskName && !taskName) return sendError(res, 400, '请输入任务名称');
  if (!hasTaskName && !hasDraft) return sendError(res, 400, '没有要保存的内容');

  const isAdmin = user.role === 'admin';
  const existing = await query(
    `SELECT task_name, draft
     FROM ai_image_tasks
     WHERE id = $1 AND ($2::boolean OR submitter_id = $3)`,
    [id, isAdmin, user.id]
  );
  if (!existing.rows[0]) return sendError(res, 404, '任务不存在或无权限修改');

  const nextDraft = hasDraft
    ? (req.body.draft && typeof req.body.draft === 'object' ? req.body.draft : null)
    : existing.rows[0].draft;
  const { rows } = await query(
    `UPDATE ai_image_tasks
     SET task_name = $1, draft = $2, updated_at = now()
     WHERE id = $3 AND ($4::boolean OR submitter_id = $5)
     RETURNING id, task_name, submitter_id, draft, created_at, updated_at`,
    [hasTaskName ? taskName : existing.rows[0].task_name, nextDraft, id, isAdmin, user.id]
  );

  const submitter = await query('SELECT name FROM users WHERE id = $1', [rows[0].submitter_id]);
  res.json({ ok: true, task: { ...rows[0], submitter_name: submitter.rows[0]?.name || '' } });
});

app.delete('/api/ai-draw/tasks/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const id = Number(req.params.id);
  if (!id) return sendError(res, 400, '记录不存在');

  const isAdmin = user.role === 'admin';
  const { rowCount } = await query(
    `DELETE FROM ai_image_tasks
     WHERE id = $1 AND ($2::boolean OR submitter_id = $3)`,
    [id, isAdmin, user.id]
  );
  if (!rowCount) return sendError(res, 404, '任务不存在或无权限删除');

  res.json({ ok: true });
});
app.get('/api/dashboard', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  res.json(dashboardPayload({ id: user.id, name: user.name, role: user.role, can_manage_team: canManageTeam(user) }));
});

app.get('/api/members', async (req, res) => {
  const { rows } = await query(
    `SELECT id, name, role
     FROM users
     WHERE status = 'active'
     ORDER BY id`
  );
  res.json({ members: rows });
});

app.get('/api/team', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (!canManageTeam(user)) return sendError(res, 403, '只有管理员或BOSS可以查看和修改团队管理');

  const { rows: groups } = await query(`
    SELECT
      g.id,
      g.name,
      COALESCE(g.note, '') AS note,
      COUNT(u.id)::int AS member_count
    FROM team_groups g
    LEFT JOIN users u ON u.team_group = g.name AND u.status = 'active'
    WHERE g.status = 'active'
    GROUP BY g.id, g.name, g.note, g.sort_order
    ORDER BY g.sort_order, g.id
  `);

  const { rows: members } = await query(`
    SELECT id, name, login_name, phone, wecom_userid, role, status, team_group, remark, created_at
    FROM users
    ORDER BY status DESC, team_group, id
  `);

  res.json({ groups, members });
});

app.post('/api/team/members', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (!canManageTeam(user)) return sendError(res, 403, '只有管理员或BOSS可以查看和修改团队管理');

  const name = String(req.body.name || '').trim();
  const phone = String(req.body.phone || '').trim();
  const wecomUserid = String(req.body.wecom_userid || '').trim();
  const remark = String(req.body.remark || '').trim();
  const groupName = String(req.body.group || '员工').trim();

  if (!name) return sendError(res, 400, '请输入用户名');
  if (!remark) return sendError(res, 400, '请输入备注名');

  const { rows: groupRows } = await query('SELECT name FROM team_groups WHERE name = $1 AND status = $2', [groupName, 'active']);
  if (!groupRows[0]) return sendError(res, 400, '分组不存在');

  const salt = crypto.randomBytes(16).toString('hex');
  try {
    const { rows } = await query(
      `INSERT INTO users (name, login_name, phone, wecom_userid, remark, team_group, role, password_salt, password_hash, status)
       VALUES ($1, $1, $2, $3, $4, $5, 'member', $6, $7, 'active')
       RETURNING id, name, login_name, phone, wecom_userid, role, status, team_group, remark, created_at`,
      [name, phone, wecomUserid || null, remark, groupName, salt, hashPassword('123456', salt)]
    );
    res.json({ ok: true, member: rows[0] });
  } catch (err) {
    if (err.code === '23505') return sendError(res, 409, '用户名已存在');
    console.error('create team member failed', err);
    sendError(res, 500, '添加成员失败');
  }
});

app.patch('/api/team/members/:id', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (!canManageTeam(user)) return sendError(res, 403, '只有管理员或BOSS可以查看和修改团队管理');

  const id = Number(req.params.id);
  const name = String(req.body.name || '').trim();
  const phone = String(req.body.phone || '').trim();
  const wecomUserid = String(req.body.wecom_userid || '').trim();
  const remark = String(req.body.remark || '').trim();
  const groupName = String(req.body.group || '员工').trim();

  if (!id) return sendError(res, 400, '记录不存在');
  if (!name) return sendError(res, 400, '请输入用户名');
  if (!remark) return sendError(res, 400, '请输入备注名');
  if (!groupName) return sendError(res, 400, '请选择分组');

  const { rows: groupRows } = await query('SELECT name FROM team_groups WHERE name = $1 AND status = $2', [groupName, 'active']);
  if (!groupRows[0]) return sendError(res, 400, '分组不存在');

  try {
    const { rows } = await query(
      `UPDATE users
       SET name = $1, login_name = $1, phone = $2, wecom_userid = $3, remark = $4, team_group = $5, updated_at = now()
       WHERE id = $6
       RETURNING id, name, login_name, phone, wecom_userid, role, status, team_group, remark, created_at`,
      [name, phone || null, wecomUserid || null, remark, groupName, id]
    );
    if (!rows[0]) return sendError(res, 404, '记录不存在');
    res.json({ ok: true, member: rows[0] });
  } catch (err) {
    if (err.code === '23505') return sendError(res, 409, '用户名已存在');
    console.error('update team member failed', err);
    sendError(res, 500, '保存成员失败');
  }
});

app.patch('/api/team/members/:id/status', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (!canManageTeam(user)) return sendError(res, 403, '只有管理员或BOSS可以查看和修改团队管理');

  const id = Number(req.params.id);
  const status = String(req.body.status || '').trim();
  if (!['active', 'disabled'].includes(status)) return sendError(res, 400, '状态不正确');

  await query('UPDATE users SET status = $1, updated_at = now() WHERE id = $2', [status, id]);
  res.json({ ok: true });
});

// 管理员查看某周的提醒记录（只读）。
app.get('/api/weekly-reports/reminders', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (user.role !== 'admin') return sendError(res, 403, '只有管理员可以查看');
  const weekStart = String(req.query.week_start || dateOnly(mondayOfWeek())).slice(0, 10);
  const pending = await listWeeklyReportReminderTargets(weekStart);
  const { rows } = await query(`
    SELECT rr.user_id, u.name, rr.wecom_userid, rr.status, rr.detail, rr.attempts, rr.updated_at
    FROM weekly_report_reminders rr
    JOIN users u ON u.id = rr.user_id
    WHERE rr.week_start = $1
    ORDER BY rr.user_id
  `, [weekStart]);
  res.json({
    week_start: weekStart,
    webhook_configured: Boolean(weeklyReportWebhook()),
    pending_unsubmitted: pending,
    reminders: rows,
  });
});

app.get('/api/weekly-reports', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const options = weekOptions();
  const weekStart = String(req.query.week_start || options[0].value).slice(0, 10);
  const isAdmin = user.role === 'admin';
  const optionValues = options.map((week) => week.value);

  const { rows: members } = await query(`
    SELECT id, name, team_group
    FROM users
    WHERE status = 'active' AND role <> 'admin'
    ORDER BY team_group, id
  `);

  const { rows: submittedRows } = await query(`
    SELECT
      r.id,
      r.user_id,
      u.name AS user_name,
      u.team_group,
      r.week_start::text AS week_start,
      r.work_content,
      r.new_skills,
      r.shortcomings,
      r.needs,
      r.next_focus,
      r.format_version,
      r.admin_comment,
      r.submitted_at,
      r.updated_at,
      c.name AS commenter_name,
      r.commented_at
    FROM weekly_reports r
    JOIN users u ON u.id = r.user_id
    LEFT JOIN users c ON c.id = r.commented_by
    WHERE r.week_start = $1
    ORDER BY r.submitted_at DESC, r.id DESC
  `, [weekStart]);

  const submittedIds = new Set(submittedRows.map((row) => row.user_id));
  const missing = members.filter((member) => !submittedIds.has(member.id));
  const myReport = submittedRows.find((row) => row.user_id === user.id) || null;
  const { rows: weekCounts } = await query(`
    SELECT r.week_start::text AS week_start, COUNT(DISTINCT r.user_id)::int AS submitted
    FROM weekly_reports r
    JOIN users u ON u.id = r.user_id
    WHERE r.week_start = ANY($1::date[]) AND u.status = 'active' AND u.role <> 'admin'
    GROUP BY r.week_start
  `, [optionValues]);
  const countMap = new Map(weekCounts.map((row) => [row.week_start, row.submitted]));

  const { rows: myReports } = user.role === 'admin'
    ? { rows: [] }
    : await query(`
      SELECT id, week_start::text AS week_start, submitted_at, updated_at
      FROM weekly_reports
      WHERE user_id = $1 AND week_start = ANY($2::date[])
      ORDER BY week_start DESC
    `, [user.id, optionValues]);
  const myReportMap = new Map(myReports.map((row) => [row.week_start, row]));

  const weekStatuses = options.map((week) => {
    const submitted = countMap.get(week.value) || 0;
    const mine = myReportMap.get(week.value) || null;
    return {
      ...week,
      submitted,
      missing: Math.max(0, members.length - submitted),
      my_report_id: mine?.id || null,
      my_submitted: Boolean(mine),
      my_updated_at: mine?.updated_at || mine?.submitted_at || null,
    };
  });

  res.json({
    is_admin: isAdmin,
    selected_week_start: weekStart,
    selected_week_label: weekLabel(weekStart),
    week_options: options,
    summary: {
      total_members: members.length,
      submitted: submittedRows.filter((row) => members.some((member) => member.id === row.user_id)).length,
      missing: missing.length,
    },
    my_report: myReport,
    week_statuses: weekStatuses,
    reports: isAdmin ? submittedRows : [],
    missing_members: isAdmin ? missing : [],
  });
});

app.post('/api/weekly-reports', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (user.role === 'admin') return sendError(res, 403, '管理员不用提交周报');

  const weekStart = String(req.body.week_start || dateOnly(mondayOfWeek())).slice(0, 10);
  const workContent = String(req.body.work_content || '').trim();
  const newSkills = String(req.body.new_skills || '').trim();
  const shortcomings = String(req.body.shortcomings || '').trim();
  const needs = String(req.body.needs || '').trim();
  const nextFocus = String(req.body.next_focus || '').trim();

  // A new report uses the new format (2). Editing an existing report keeps that report's own format.
  const { rows: existingRows } = await query(
    'SELECT format_version FROM weekly_reports WHERE user_id = $1 AND week_start = $2',
    [user.id, weekStart]
  );
  const formatVersion = existingRows[0] ? Number(existingRows[0].format_version || 1) : 2;
  if (formatVersion >= 2) {
    if (!workContent) return sendError(res, 400, '请至少填写本周工作内容（量化数据，不要流水账）');
  } else if (!workContent || !nextFocus) {
    return sendError(res, 400, '请至少填写本周工作内容和下周工作重点');
  }

  const { rows } = await query(`
    INSERT INTO weekly_reports (
      user_id, week_start, work_content, new_skills, shortcomings, needs, next_focus, format_version, submitted_at, updated_at
    )
    VALUES ($1, $2, $3, $4, $5, $6, $7, 2, now(), now())
    ON CONFLICT (user_id, week_start) DO UPDATE SET
      work_content = excluded.work_content,
      new_skills = excluded.new_skills,
      shortcomings = excluded.shortcomings,
      needs = excluded.needs,
      next_focus = excluded.next_focus,
      updated_at = now()
    RETURNING *
  `, [user.id, weekStart, workContent, newSkills, shortcomings, needs, nextFocus]);

  res.json({ ok: true, report: rows[0] });
});

app.patch('/api/weekly-reports/:id/comment', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (user.role !== 'admin') return sendError(res, 403, '只有管理员可以点评周报');

  const id = Number(req.params.id);
  const comment = String(req.body.comment || '').trim();
  const { rows } = await query(`
    UPDATE weekly_reports
    SET admin_comment = $1, commented_by = $2, commented_at = now(), updated_at = now()
    WHERE id = $3
    RETURNING *
  `, [comment, user.id, id]);

    if (!rows[0]) return sendError(res, 404, '记录不存在');
  res.json({ ok: true, report: rows[0] });
});

app.get('/api/tk/products', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const shop = String(req.query.shop || 'oku');
  const search = String(req.query.search || '').trim();
  const syncedProductFilter = '(p.external_product_id IS NOT NULL OR p.synced_at IS NOT NULL)';
  const where = ['p.shop_id = ?', syncedProductFilter];
  const params = [shop];

  if (search) {
    where.push('(p.name LIKE ? OR p.sku LIKE ? OR p.external_product_id LIKE ?)');
    params.push(`%${search}%`, `%${search}%`, `%${search}%`);
  }

  const shops = tkDb.prepare(`
    SELECT s.id, s.name, s.color, COUNT(p.id) AS product_count
    FROM shops s
    LEFT JOIN products p ON p.shop_id = s.id AND ${syncedProductFilter}
    GROUP BY s.id, s.name, s.color
    ORDER BY s.id
  `).all();

  const rows = tkDb.prepare(`
    SELECT
      p.id,
      p.shop_id,
      p.external_product_id,
      p.sku,
      p.name,
      p.emoji,
      p.status,
      p.image_url,
      p.synced_at,
      COUNT(sa.id) AS sample_count,
      SUM(CASE WHEN sa.status = 'pending' THEN 1 ELSE 0 END) AS pending_samples
    FROM products p
    LEFT JOIN samples sa ON sa.product_id = p.id
    WHERE ${where.join(' AND ')}
    GROUP BY p.id
    ORDER BY
      CASE WHEN p.synced_at IS NULL THEN 1 ELSE 0 END,
      p.synced_at DESC,
      p.id DESC
    LIMIT 300
  `).all(...params);

  const summary = tkDb.prepare(`
    SELECT
      COUNT(*) AS total,
      SUM(CASE WHEN status IN ('ACTIVATE','ACTIVE','ONLINE','sample') THEN 1 ELSE 0 END) AS active,
      SUM(CASE WHEN synced_at IS NOT NULL THEN 1 ELSE 0 END) AS synced
    FROM products
    WHERE shop_id = ? AND (external_product_id IS NOT NULL OR synced_at IS NOT NULL)
  `).get(shop);

  res.json({ shop, shops, summary, products: rows });
});

app.patch('/api/me/password', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  const currentPassword = String(req.body.current_password || '');
  const newPassword = String(req.body.new_password || '');
  if (newPassword.length < 6) return sendError(res, 400, '新密码至少需要 6 位');
  const result = await query('SELECT password_salt, password_hash FROM users WHERE id = $1 AND status = \'active\'', [user.id]);
  const row = result.rows[0];
  if (!row || hashPassword(currentPassword, row.password_salt) !== row.password_hash) return sendError(res, 400, '当前密码不正确');
  const salt = crypto.randomBytes(16).toString('hex');
  await query('UPDATE users SET password_salt = $1, password_hash = $2, updated_at = now() WHERE id = $3', [salt, hashPassword(newPassword, salt), user.id]);
  res.json({ ok: true });
});

app.patch('/api/team/members/:id/password', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  if (user.role !== 'admin') return sendError(res, 403, '只有管理员可以修改员工密码');
  const newPassword = String(req.body.new_password || '');
  if (newPassword.length < 6) return sendError(res, 400, '新密码至少需要 6 位');
  const salt = crypto.randomBytes(16).toString('hex');
  const result = await query('UPDATE users SET password_salt = $1, password_hash = $2, updated_at = now() WHERE id = $3 AND status = \'active\' RETURNING id', [salt, hashPassword(newPassword, salt), req.params.id]);
  if (!result.rows[0]) return sendError(res, 404, '员工不存在或已停用');
  res.json({ ok: true });
});

app.use('/api', createOperationCenter({ query, getSessionUser, sendError }));
app.use('/api', videoV2);

const sampleSubmissionColumns = [
  'sample_status',
  'listing_status',
  'urgency',
  'submit_date',
  'developer',
  'lister',
  'shipper',
  'product_keywords',
  'brand',
  'store_name',
  'delivery_method',
  'lead_time',
  'variant_attribute',
  'variant_name',
  'source_url',
  'product_note',
  'parent_asin_us',
  'shipping_channel',
  'quantity',
  'is_shipped',
  'parent_asin_au',
  'transparency_plan',
  'link_status',
  'price_jp',
  'contact_group',
  'start_time',
  'reference_text',
  'need_follow_sale',
  'erp_listed',
  'direct_review',
  'ads_enabled',
  'copywriting_quality',
  'a_plus',
];

const sampleStatusMap = {
  pending: '待审核',
  testing: '测品中',
  passed: '测品通过',
  failed: '测品失败',
  converted: '已转正式商品',
};

function normalizeSampleStatus(value) {
  const text = String(value || '').trim();
  if (Object.values(sampleStatusMap).includes(text)) return text;
  return sampleStatusMap[text] || '待审核';
}

app.get('/api/sample-submissions', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const search = String(req.query.search || '').trim();
  const status = String(req.query.status || 'all').trim();
  const params = [];
  const whereParts = [];
  if (search) {
    params.push(`%${search}%`);
    whereParts.push(`(
      product_keywords ILIKE $${params.length}
      OR brand ILIKE $${params.length}
      OR store_name ILIKE $${params.length}
      OR product_note ILIKE $${params.length}
      OR source_url ILIKE $${params.length}
      OR variant_name ILIKE $${params.length}
    )`);
  }
  if (status && status !== 'all' && sampleStatusMap[status]) {
    params.push(sampleStatusMap[status]);
    whereParts.push(`COALESCE(sample_status, '待审核') = $${params.length}`);
  }
  const where = whereParts.length ? `WHERE ${whereParts.join(' AND ')}` : '';

  const { rows: summaryRows } = await query(`
    SELECT
      COUNT(*)::int AS total,
      COUNT(*) FILTER (WHERE COALESCE(sample_status, '待审核') = '待审核')::int AS pending,
      COUNT(*) FILTER (WHERE sample_status = '测品中')::int AS testing,
      COUNT(*) FILTER (WHERE sample_status = '测品通过')::int AS passed,
      COUNT(*) FILTER (WHERE sample_status = '测品失败')::int AS failed,
      COUNT(*) FILTER (WHERE sample_status = '已转正式商品')::int AS converted
    FROM product_sample_submissions
  `);

  const { rows } = await query(`
    SELECT
      s.*,
      u.name AS submitter_name,
      r.name AS reviewer_name
    FROM product_sample_submissions s
    LEFT JOIN users u ON u.id = s.submitter_id
    LEFT JOIN users r ON r.id = s.reviewer_id
    ${where}
    ORDER BY s.created_at DESC, s.id DESC
    LIMIT 300
  `, params);

  res.json({ summary: summaryRows[0] || {}, submissions: rows });
});

app.post('/api/sample-submissions', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const payload = {};
  for (const column of sampleSubmissionColumns) {
    payload[column] = String(req.body[column] || '').trim();
  }
  payload.sample_status = normalizeSampleStatus(payload.sample_status);
  if (!payload.product_keywords) return sendError(res, 400, '请输入产品关键词');
  if (!payload.brand) return sendError(res, 400, '请输入品牌');
  if (!payload.store_name) return sendError(res, 400, '请输入上架店铺');

  const submitDate = payload.submit_date && /^\d{4}-\d{2}-\d{2}$/.test(payload.submit_date)
    ? payload.submit_date
    : null;
  payload.submit_date = submitDate;

  const columns = ['submitter_id', ...sampleSubmissionColumns];
  const placeholders = columns.map((_, index) => `$${index + 1}`);
  const values = [user.id, ...sampleSubmissionColumns.map((column) => payload[column])];

  const { rows } = await query(`
    INSERT INTO product_sample_submissions (${columns.join(', ')})
    VALUES (${placeholders.join(', ')})
    RETURNING *
  `, values);

  res.json({ ok: true, submission: { ...rows[0], submitter_name: user.name } });
});

app.patch('/api/sample-submissions/:id/status', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const id = Number(req.params.id);
  if (!id) return sendError(res, 400, '记录不存在');

  const sampleStatus = normalizeSampleStatus(req.body.sample_status);
  const reviewNote = String(req.body.review_note || '').trim();
  const { rows } = await query(`
    UPDATE product_sample_submissions
    SET sample_status = $1,
        reviewer_id = $2,
        reviewed_at = now(),
        review_note = $3,
        updated_at = now()
    WHERE id = $4
    RETURNING *
  `, [sampleStatus, user.id, reviewNote, id]);

  if (!rows[0]) return sendError(res, 404, '测品记录不存在');
  res.json({ ok: true, submission: { ...rows[0], reviewer_name: user.name } });
});

app.get('/api/amazon-ads/config', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');
  res.json(lingxingConfigStatus());
});

app.get('/api/amazon-ads/overview', async (req, res) => {
  const user = await getSessionUser(req);
  if (!user) return sendError(res, 401, '未登录');

  const today = dateOnly(new Date());
  const startDate = String(req.query.start_date || today).slice(0, 10);
  const endDate = String(req.query.end_date || today).slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(startDate) || !/^\d{4}-\d{2}-\d{2}$/.test(endDate)) {
    return sendError(res, 400, '日期格式不正确');
  }

  try {
    const payload = await requestLingxingAmazonAds({ startDate, endDate });
    res.json({ ...payload, start_date: startDate, end_date: endDate });
  } catch (err) {
    console.error('lingxing amazon ads request failed', err);
    res.status(err.status || 502).json({
      error: err.message || '领星广告接口请求失败',
      config: lingxingConfigStatus(),
      payload: err.payload || null,
    });
  }
});


// ─────────────────────────────────────────────────────────────
// 周报提醒：每周日北京时间 18:00 起，给本周还没提交周报的在职员工发企微提醒。
// 发送方式沿用项目现有的企业微信群机器人 webhook，并用员工资料里的 wecom_userid @ 到本人。
// webhook 地址优先读环境变量 QYWX_WEEKLY_REPORT_WEBHOOK，未设置时使用奥吉米亚群机器人地址。
// WEEKLY_REPORT_REMINDER_ENABLED=false 可关闭定时检查。
// ─────────────────────────────────────────────────────────────
// 周报提醒发到奥吉米亚企微群。环境变量 QYWX_WEEKLY_REPORT_WEBHOOK 优先；未设置时使用已确认的群机器人地址。
const WEEKLY_REPORT_WEBHOOK_DEFAULT = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=507bafaa-5d95-471b-98ba-7ab1871b7a1b';
function weeklyReportWebhook() {
  return String(process.env.QYWX_WEEKLY_REPORT_WEBHOOK || WEEKLY_REPORT_WEBHOOK_DEFAULT || '').trim();
}
const WEEKLY_REMINDER_CHECK_MS = 60 * 1000;
let weeklyReminderTimer = null;
let weeklyReminderRunning = false;

function shanghaiClock(date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', weekday: 'short', hourCycle: 'h23',
  }).formatToParts(date);
  const get = (type) => parts.find((part) => part.type === type)?.value || '';
  return {
    date: `${get('year')}-${get('month')}-${get('day')}`,
    weekday: get('weekday'),
    hour: Number(get('hour')),
    minute: Number(get('minute')),
  };
}

function shiftDateOnly(dateText, days) {
  const d = new Date(`${dateText}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

// 只在周日北京时间 18:00 到 24:00 之间触发；返回本周周一，否则返回 null。
function weeklyReminderDueWeek(date = new Date()) {
  const clock = shanghaiClock(date);
  if (clock.weekday !== 'Sun' || clock.hour < 18) return null;
  return shiftDateOnly(clock.date, -6);
}

async function ensureWeeklyReminderSchema() {
  await query(`
    CREATE TABLE IF NOT EXISTS weekly_report_reminders (
      id SERIAL PRIMARY KEY,
      user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      week_start DATE NOT NULL,
      wecom_userid VARCHAR(100),
      status VARCHAR(30) NOT NULL,
      detail TEXT DEFAULT '',
      attempts INT NOT NULL DEFAULT 0,
      created_at TIMESTAMP DEFAULT now(),
      updated_at TIMESTAMP DEFAULT now(),
      UNIQUE(user_id, week_start)
    )
  `);
}

// 本周还没提交周报的在职员工（管理员不用提交，排除；停用员工排除；已离职的胡辉排除）。
async function listWeeklyReportReminderTargets(weekStart) {
  const { rows } = await query(`
    SELECT u.id, u.name, u.wecom_userid
    FROM users u
    WHERE u.status = 'active'
      AND u.role <> 'admin'
      AND u.name <> '胡辉'
      AND COALESCE(u.login_name, '') <> '胡辉'
      AND NOT EXISTS (
        SELECT 1 FROM weekly_reports r WHERE r.user_id = u.id AND r.week_start = $1
      )
    ORDER BY u.id
  `, [weekStart]);
  return rows.map((row) => ({
    user_id: row.id,
    name: row.name,
    wecom_userid: String(row.wecom_userid || '').trim(),
  }));
}

async function postWeeklyReminderToWecom(webhook, target, weekStart) {
  const weekEnd = shiftDateOnly(weekStart, 6);
  const content = `${target.name}，本周（${weekStart} 至 ${weekEnd}）的周报还没有提交，别忘了在今天提交周报。`;
  const response = await fetch(webhook, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      msgtype: 'text',
      text: { content, mentioned_list: [target.wecom_userid] },
    }),
    signal: AbortSignal.timeout(15000),
  });
  const text = await response.text();
  let data = {};
  try { data = JSON.parse(text || '{}'); } catch (_) {}
  if (!response.ok || Number(data.errcode || 0) !== 0) {
    throw new Error(data.errmsg || `HTTP ${response.status}`);
  }
}

async function saveWeeklyReminderResult(weekStart, target, status, detail) {
  await query(`
    INSERT INTO weekly_report_reminders (user_id, week_start, wecom_userid, status, detail, attempts, updated_at)
    VALUES ($1, $2, $3, $4, $5, 1, now())
    ON CONFLICT (user_id, week_start) DO UPDATE SET
      wecom_userid = excluded.wecom_userid,
      status = excluded.status,
      detail = excluded.detail,
      attempts = weekly_report_reminders.attempts + 1,
      updated_at = now()
  `, [target.user_id, weekStart, target.wecom_userid || null, status, detail || '']);
}

async function runWeeklyReportReminders(weekStart, { dryRun = false } = {}) {
  const targets = await listWeeklyReportReminderTargets(weekStart);
  const { rows: doneRows } = await query(
    'SELECT user_id, status FROM weekly_report_reminders WHERE week_start = $1',
    [weekStart]
  );
  const doneMap = new Map(doneRows.map((row) => [row.user_id, row.status]));
  const webhook = weeklyReportWebhook();
  const summary = { week_start: weekStart, dry_run: dryRun, webhook_configured: Boolean(webhook), targets: [] };

  for (const target of targets) {
    const previous = doneMap.get(target.user_id) || null;
    const item = { ...target, previous_status: previous };
    if (previous === 'sent') {
      item.status = 'already_sent';
    } else if (!target.wecom_userid) {
      item.status = 'missing_wecom_userid';
      if (!dryRun && previous !== 'missing_wecom_userid') {
        await saveWeeklyReminderResult(weekStart, target, 'missing_wecom_userid', '员工资料里没有企微账号，未发送');
      }
      console.warn(`[weekly-reminder] ${target.name} 没有企微账号，未发送提醒`);
    } else if (!webhook) {
      item.status = 'missing_webhook';
      if (!dryRun && previous !== 'missing_webhook') {
        await saveWeeklyReminderResult(weekStart, target, 'missing_webhook', '未配置 QYWX_WEEKLY_REPORT_WEBHOOK，未发送');
      }
      console.warn(`[weekly-reminder] 未配置 QYWX_WEEKLY_REPORT_WEBHOOK，${target.name} 的提醒未发送`);
    } else if (dryRun) {
      item.status = 'would_send';
    } else {
      try {
        await postWeeklyReminderToWecom(webhook, target, weekStart);
        item.status = 'sent';
        await saveWeeklyReminderResult(weekStart, target, 'sent', '');
        console.log(`[weekly-reminder] 已提醒 ${target.name}（${weekStart}）`);
      } catch (error) {
        item.status = 'failed';
        item.error = error.message;
        await saveWeeklyReminderResult(weekStart, target, 'failed', String(error.message || '').slice(0, 500));
        console.error(`[weekly-reminder] 提醒 ${target.name} 失败：`, error.message);
      }
    }
    summary.targets.push(item);
  }
  return summary;
}

function startWeeklyReportReminderScheduler() {
  if (weeklyReminderTimer) return;
  if (String(process.env.WEEKLY_REPORT_REMINDER_ENABLED || '').toLowerCase() === 'false') {
    console.log('[weekly-reminder] disabled by WEEKLY_REPORT_REMINDER_ENABLED=false');
    return;
  }
  weeklyReminderTimer = setInterval(async () => {
    if (weeklyReminderRunning) return;
    const weekStart = weeklyReminderDueWeek();
    if (!weekStart) return;
    weeklyReminderRunning = true;
    try {
      await runWeeklyReportReminders(weekStart);
    } catch (error) {
      console.error('[weekly-reminder] check failed:', error.message);
    } finally {
      weeklyReminderRunning = false;
    }
  }, WEEKLY_REMINDER_CHECK_MS);
}

app.get('/', (req, res) => {
  res.sendFile(path.join(ROOT, 'index.html'));
});

async function start() {
  await query('SELECT 1');
  await ensureSeedData();
  await ensureTeamSchema();
  await ensureWeeklyReminderSchema();
  await videoV2.ensureVideoSchema();
  await videoV2.startLeaseReaper();
  tkApp.startShopSyncScheduler?.();
  // The root ERP process must also start the Agent's daily workflow runner.
  tkApp.startAgentScheduler?.();
  startWeeklyReportReminderScheduler();
  app.listen(PORT, '0.0.0.0', () => {
    console.log(`濂ュ悏绫充簹 ERP running at http://0.0.0.0:${PORT}`);
    console.log(`TK 杈句汉绠＄悊绯荤粺 mounted at http://0.0.0.0:${PORT}/tk/`);
  });
}

start().catch((err) => {
  console.error('ERP server failed to start', err);
  process.exit(1);
});



