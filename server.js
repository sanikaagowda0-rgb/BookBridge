import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import express from 'express';
import multer from 'multer';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT || 3000);
const UPLOAD_ROOT = path.resolve(__dirname, 'uploads');
fs.mkdirSync(UPLOAD_ROOT, { recursive: true });

const app = express();
app.set('trust proxy', 1);
app.use(express.urlencoded({ extended: true, limit: '2mb' }));
app.use(express.json({ limit: '1mb' }));

const ALLOWED_EXT = new Set(['png', 'jpg', 'jpeg', 'webp']);
const upload = multer({
  storage: multer.memoryStorage(),
  limits: { fileSize: 5 * 1024 * 1024 },
  fileFilter: (_req, file, cb) => {
    const ext = path.extname(file.originalname || '').slice(1).toLowerCase();
    if (!ALLOWED_EXT.has(ext)) {
      return cb(new Error('Only PNG, JPG, JPEG, or WEBP images are allowed.'));
    }
    cb(null, true);
  },
});

app.use('/static', express.static(path.join(__dirname, 'static')));
app.get('/uploads/:filename', (req, res) => {
  const safeName = path.basename(String(req.params.filename || ''));
  const target = path.resolve(UPLOAD_ROOT, safeName);
  if (!target.startsWith(UPLOAD_ROOT + path.sep) || !fs.existsSync(target)) {
    return res.status(404).send('Not found');
  }
  return res.sendFile(target);
});

app.use((_req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
  next();
});

const sessions = new Map();
const SESSION_COOKIE = 'bb_session';

function parseCookies(req) {
  const out = {};
  const raw = req.headers.cookie || '';
  for (const part of raw.split(';')) {
    const idx = part.indexOf('=');
    if (idx > 0) out[part.slice(0, idx).trim()] = decodeURIComponent(part.slice(idx + 1).trim());
  }
  return out;
}

function setSessionCookie(res, sid, req) {
  const isHttps = req.secure || String(req.headers['x-forwarded-proto'] || '').includes('https');
  const flags = [
    `${SESSION_COOKIE}=${encodeURIComponent(sid)}`,
    'Path=/',
    'HttpOnly',
    isHttps ? 'SameSite=None' : 'SameSite=Lax',
    ...(isHttps ? ['Secure', 'Partitioned'] : []),
  ];
  res.setHeader('Set-Cookie', flags.join('; '));
}

function clearSessionCookie(res, req) {
  const isHttps = req.secure || String(req.headers['x-forwarded-proto'] || '').includes('https');
  const flags = [
    `${SESSION_COOKIE}=`,
    'Path=/',
    'Max-Age=0',
    'HttpOnly',
    isHttps ? 'SameSite=None' : 'SameSite=Lax',
    ...(isHttps ? ['Secure', 'Partitioned'] : []),
  ];
  res.setHeader('Set-Cookie', flags.join('; '));
}

function getSession(req, res) {
  const cookies = parseCookies(req);
  let sid = cookies[SESSION_COOKIE];
  if (!sid || !sessions.has(sid)) {
    sid = crypto.randomBytes(24).toString('hex');
    sessions.set(sid, { user_id: null, csrf_token: crypto.randomBytes(24).toString('hex'), flashes: [] });
    setSessionCookie(res, sid, req);
  }
  return { sid, data: sessions.get(sid) };
}

function rotateSession(res, req, userId) {
  const old = parseCookies(req)[SESSION_COOKIE];
  if (old) sessions.delete(old);
  const sid = crypto.randomBytes(24).toString('hex');
  const data = { user_id: userId, csrf_token: crypto.randomBytes(24).toString('hex'), flashes: [] };
  sessions.set(sid, data);
  setSessionCookie(res, sid, req);
  return data;
}

function flash(sess, message, category = 'success') {
  sess.flashes.push({ message, category });
}

function popFlashes(sess) {
  const list = sess.flashes.slice();
  sess.flashes = [];
  return list;
}

function verifyCsrf(req, sess) {
  const origin = req.headers.origin;
  if (origin) {
    try {
      const originHost = new URL(origin).host;
      const reqHost = req.headers['x-forwarded-host'] || req.headers.host || '';
      if (originHost && reqHost && originHost !== reqHost) return false;
    } catch {
      return false;
    }
  }
  const sent = String((req.body && req.body.csrf_token) || req.headers['x-csrf-token'] || '');
  const expected = String(sess.csrf_token || '');
  if (!sent || !expected || sent.length !== expected.length) return false;
  return crypto.timingSafeEqual(Buffer.from(sent), Buffer.from(expected));
}

function runBridge(action, payload = {}) {
  return new Promise((resolve, reject) => {
    const child = execFile('python3', ['preview_db.py', action], { cwd: __dirname, maxBuffer: 10 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) return reject(new Error(stderr || err.message));
      try {
        resolve(JSON.parse(stdout));
      } catch (parseErr) {
        reject(new Error(`Invalid bridge JSON: ${parseErr.message}`));
      }
    });
    child.stdin.write(JSON.stringify(payload));
    child.stdin.end();
  });
}

function esc(val) {
  return String(val ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function statusSlug(val) {
  return String(val || '').toLowerCase().replaceAll(' ', '-');
}

function safeNext(target, fallback) {
  const s = String(target || '');
  if (s.startsWith('/') && !s.startsWith('//') && !s.includes('\\')) return s;
  return fallback;
}

function renderCoverHtml(title, author, category, coverUrl, bg = '#1B4332', ink = '#F4EFE2', lazy = true) {
  if (coverUrl) {
    return `<img src="${esc(coverUrl)}" alt="${esc(title)} cover"${lazy ? ' loading="lazy"' : ''}>`;
  }
  return `<div class="book-cover-cloth" style="background-color:${esc(bg)};color:${esc(ink)};">
    <span class="cloth-spine"></span>
    <span class="cloth-cat">${esc(category)}</span>
    <span class="cloth-title">${esc(title)}</span>
    <span class="cloth-author">${esc(author)}</span>
  </div>`;
}

function renderBarChart(dataObj, wide = false) {
  const entries = Object.entries(dataObj || {});
  const maxVal = Math.max(...entries.map(([, v]) => Number(v) || 0), 1);
  return `<div class="bar-chart">${entries
    .map(([label, val]) => {
      const pct = Math.round(((Number(val) || 0) / maxVal) * 100);
      const slug = statusSlug(label);
      return `<div class="bar-row${wide ? ' bar-row-wide' : ''}">
        <span class="bar-label" title="${esc(label)}">${esc(label)}</span>
        <div class="bar-track"><div class="bar-fill bar-fill-${esc(slug)}" style="width:${pct}%;"></div></div>
        <span class="bar-val tabular">${esc(val)}</span>
      </div>`;
    })
    .join('')}</div>`;
}

const COLLECTION_LOCATION = 'Cambridge Institute of Technology, K. R. Puram, Bengaluru, Karnataka.';
const COLLECTION_TIMINGS = 'Monday to Friday, 9:00 AM – 5:00 PM.';
const SINGLE_LIBRARIAN_MESSAGE = 'LIBRARIAN ACCOUNT ALREADY EXISTS. Please contact the existing librarian for access.';
const ALLOWED_DURATIONS = [7, 14, 21, 30];
const EXTENSION_DAY_OPTIONS = [2, 3, 5, 7, 10, 14];
const LOST_REPORT_STATUSES = ['Submitted', 'Under Review', 'Action Required', 'Resolved'];

function renderCollectionBox(compact = false) {
  return `<div class="collection-box${compact ? ' collection-box-compact' : ''}">
    <div class="collection-box-title">Book Collection Information</div>
    <div class="collection-box-grid">
      <div><span class="collection-label">Collection Location</span><span class="collection-value">${esc(COLLECTION_LOCATION)}</span></div>
      <div><span class="collection-label">Collection Timings</span><span class="collection-value">${esc(COLLECTION_TIMINGS)}</span></div>
    </div>
    <p class="collection-note">Physical books are collected and returned in person after librarian approval.</p>
  </div>`;
}

function renderAccessRestrictedModal(popup) {
  if (!popup) return '';
  return `<div id="accessRestrictedModal" class="modal-backdrop is-open" data-auto-open="true" role="dialog" aria-modal="true" aria-labelledby="accessModalTitle">
    <div class="modal-card access-modal-card">
      <div class="access-modal-badge">College Domain Required</div>
      <h3 id="accessModalTitle">${esc(popup.title || 'ACCESS RESTRICTED!')}</h3>
      <p>${esc(popup.message || 'Sorry! BookBridge is exclusively available to students of Cambridge Institute of Technology. Please register using your official college email address.')}</p>
      <div class="modal-actions" style="justify-content:center;">
        <button type="button" id="accessModalClose" class="btn btn-primary btn-sm">OK, Got It</button>
      </div>
    </div>
  </div>`;
}

function renderLayout({ title, activePath, user, hasAdmin, csrf, flashes, bodyHtml, accessPopup = null }) {
  const act = (p) => (activePath === p ? ' class="active"' : '');
  let desktopLinks = '';
  let mobileLinks = '';
  if (user && user.role === 'admin') {
    desktopLinks = `
      <li><a href="/"${act('/')}>Home</a></li>
      <li><a href="/explore"${act('/explore')}>Explore Books</a></li>
      <li><a href="/categories"${act('/categories')}>Categories</a></li>
      <li><a href="/exchange"${act('/exchange')}>Book Exchange</a></li>
      <li><a href="/about"${act('/about')}>About Us</a></li>
      <li><a href="/contact"${act('/contact')}>Contact</a></li>
      <li><a href="/librarian"${act('/librarian')}>Librarian Dashboard</a></li>`;
    mobileLinks = `
      <a href="/">Home</a><a href="/explore">Explore Books</a><a href="/categories">Categories</a>
      <a href="/exchange">Book Exchange</a><a href="/about">About Us</a><a href="/contact">Contact</a>
      <a href="/librarian">Librarian Dashboard</a>
      <div class="drawer-actions"><form method="post" action="/logout" style="width:100%"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-secondary">Logout</button></form></div>`;
  } else if (user) {
    desktopLinks = `
      <li><a href="/"${act('/')}>Home</a></li>
      <li><a href="/explore"${act('/explore')}>Explore Books</a></li>
      <li><a href="/borrow"${act('/borrow')}>Borrow Book</a></li>
      <li><a href="/exchange"${act('/exchange')}>Book Exchange</a></li>
      <li><a href="/categories"${act('/categories')}>Categories</a></li>
      <li><a href="/dashboard"${act('/dashboard')}>My Dashboard</a></li>
      <li><a href="/my-books"${act('/my-books')}>My Books</a></li>
      <li><a href="/my-exchange"${act('/my-exchange')}>My Exchange</a></li>
      <li><a href="/profile"${act('/profile')}>Profile</a></li>`;
    mobileLinks = `
      <a href="/">Home</a><a href="/explore">Explore Books</a><a href="/borrow">Borrow Book</a>
      <a href="/exchange">Book Exchange</a><a href="/categories">Categories</a>
      <a href="/dashboard">My Dashboard</a><a href="/my-books">My Books</a><a href="/my-exchange">My Exchange</a><a href="/profile">Profile</a>
      <div class="drawer-actions"><form method="post" action="/logout" style="width:100%"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-secondary">Logout</button></form></div>`;
  } else {
    desktopLinks = `
      <li><a href="/"${act('/')}>Home</a></li>
      <li><a href="/explore"${act('/explore')}>Explore Books</a></li>
      <li><a href="/borrow"${act('/borrow')}>Borrow Book</a></li>
      <li><a href="/exchange"${act('/exchange')}>Book Exchange</a></li>
      <li><a href="/categories"${act('/categories')}>Categories</a></li>
      <li><a href="/about"${act('/about')}>About Us</a></li>
      <li><a href="/contact"${act('/contact')}>Contact</a></li>`;
    mobileLinks = `
      <a href="/">Home</a><a href="/explore">Explore Books</a><a href="/borrow">Borrow Book</a>
      <a href="/exchange">Book Exchange</a><a href="/categories">Categories</a><a href="/about">About Us</a><a href="/contact">Contact</a>
      <a href="/student/login">Student Login</a><a href="/student/register">Student Register</a><a href="/librarian/login">Librarian Login</a>`;
  }

  const desktopActions = user
    ? `<form method="post" action="/logout" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-secondary btn-sm">Logout</button></form>`
    : `<a href="/student/login" class="btn btn-secondary btn-sm">Student Login</a>
       <a href="/student/register" class="btn btn-primary btn-sm">Student Register</a>
       <a href="/librarian/login" class="btn btn-gold btn-sm">Librarian Login</a>`;

  const flashHtml = flashes.length
    ? `<div class="flash-container" role="status" aria-live="polite">${flashes
        .map((f) => `<div class="flash-item flash-${esc(f.category)}"><span>${esc(f.message)}</span><button type="button" class="flash-dismiss" aria-label="Dismiss message">&times;</button></div>`)
        .join('')}</div>`
    : '';

  const year = new Date().getFullYear();
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>${esc(title)}</title>
  <meta name="description" content="BookBridge is an exclusive digital library and community book exchange platform for Computer Science and Engineering (CSE) students.">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=Playfair+Display:ital,wght@0,500;0,600;0,700;1,500&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body>
  <header class="site-header">
    <nav class="nav-wrap" aria-label="Primary navigation">
      <a class="brand" href="/">
        <span class="brand-mark" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <path d="M2 5.5A2.5 2.5 0 0 1 4.5 3H10a2 2 0 0 1 2 2v14a2 2 0 0 0-2-2H4.5A2.5 2.5 0 0 0 2 19.5V5.5z"/>
            <path d="M22 5.5A2.5 2.5 0 0 0 19.5 3H14a2 2 0 0 0-2 2v14a2 2 0 0 1 2-2h5.5A2.5 2.5 0 0 1 22 19.5V5.5z"/>
          </svg>
        </span>
        <span class="brand-text">
          <span class="brand-name">BookBridge</span>
          <span class="brand-sub">CSE Digital Library</span>
        </span>
      </a>
      <ul class="nav-links">${desktopLinks}</ul>
      <div class="nav-actions">${desktopActions}</div>
      <button type="button" id="mobileMenuBtn" class="mobile-menu-btn" aria-label="Toggle menu" aria-expanded="false">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
          <line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/>
        </svg>
      </button>
    </nav>
    <div id="mobileDrawer" class="mobile-drawer">${mobileLinks}</div>
  </header>
  ${flashHtml}
  <main>${bodyHtml}</main>
  <footer class="site-footer">
    <div class="container">
      <div class="footer-grid">
        <div>
          <div class="footer-brand-name">BOOKBRIDGE</div>
          <div class="footer-tagline">&ldquo;CSE Digital Library &amp; Community Book Exchange.&rdquo;</div>
          <p style="font-size:0.88rem;max-width:340px;">A dedicated digital library and peer book exchange built exclusively for Computer Science and Engineering students.</p>
        </div>
        <div class="footer-col">
          <h4>CSE Library</h4>
          <ul>
            <li><a href="/explore">Explore Textbooks</a></li>
            <li><a href="/borrow">Borrow Book</a></li>
            <li><a href="/categories">13 CSE Categories</a></li>
            <li><a href="/exchange">Book Exchange</a></li>
          </ul>
        </div>
        <div class="footer-col">
          <h4>Portals</h4>
          <ul>
            ${
              user && user.role === 'admin'
                ? '<li><a href="/librarian">Librarian Dashboard</a></li><li><a href="/librarian?section=extensions">Extension Requests</a></li><li><a href="/librarian?section=lost-reports">Lost Book Reports</a></li>'
                : user
                  ? '<li><a href="/dashboard">My Dashboard</a></li><li><a href="/my-books">My Books</a></li><li><a href="/my-exchange">My Exchange</a></li><li><a href="/profile">Profile</a></li>'
                  : `<li><a href="/student/login">Student Login</a></li><li><a href="/student/register">Student Register</a></li><li><a href="/librarian/login">Librarian Login</a></li>${!hasAdmin ? '<li><a href="/admin/setup">Librarian Setup</a></li>' : ''}`
            }
          </ul>
        </div>
        <div class="footer-col">
          <h4>Collection Desk</h4>
          <ul>
            <li style="font-size:0.84rem;color:rgba(248,245,236,0.78);">${esc(COLLECTION_LOCATION)}</li>
            <li style="font-size:0.84rem;color:rgba(248,245,236,0.78);">${esc(COLLECTION_TIMINGS)}</li>
            <li><a href="/about">About BookBridge</a></li>
            <li><a href="/contact">Contact</a></li>
          </ul>
        </div>
      </div>
      <div class="footer-bottom">
        <span>&copy; ${year} BookBridge — Digital Public Library &amp; Book Exchange System.</span>
        <span>Cambridge Institute of Technology &middot; Python, Flask &amp; SQLite.</span>
      </div>
    </div>
  </footer>
  <div id="confirmModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="confirmModalTitle">
    <div class="modal-card">
      <h3 id="confirmModalTitle">Confirm Action</h3>
      <p id="confirmModalMessage">Are you sure you want to continue?</p>
      <div class="modal-actions">
        <button type="button" id="confirmModalCancel" class="btn btn-secondary btn-sm">Cancel</button>
        <button type="button" id="confirmModalAccept" class="btn btn-danger btn-sm">Confirm</button>
      </div>
    </div>
  </div>
  ${renderAccessRestrictedModal(accessPopup)}
  <script src="/static/js/script.js"></script>
</body>
</html>`;
}

function renderErrorPage(res, ctx, code, title, message) {
  return res.status(code).send(
    renderLayout({
      title: `${title} — BookBridge CSE`,
      activePath: '',
      user: ctx.user,
      hasAdmin: ctx.hasAdmin,
      csrf: ctx.sess.csrf_token,
      flashes: popFlashes(ctx.sess),
      bodyHtml: `<div class="container"><div class="error-wrap">
        <div class="error-code">${esc(code)}</div>
        <h1 style="font-size:1.85rem;">${esc(title)}</h1>
        <p style="color:var(--ink-soft);margin-bottom:26px;">${esc(message)}</p>
        <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;">
          <a href="/" class="btn btn-primary">Return Home</a>
          <a href="/explore" class="btn btn-secondary">Explore CSE Books</a>
        </div>
      </div></div>`,
    }),
  );
}

app.use(async (req, res, next) => {
  try {
    const { data: sess } = getSession(req, res);
    const info = await runBridge('get_user', { user_id: sess.user_id });
    if (sess.user_id && !info.user) sess.user_id = null;
    req.bb = { sess, user: info.user, hasAdmin: Boolean(info.has_admin) };
    next();
  } catch (err) {
    next(err);
  }
});

function isAllowedStudentEmail(email) {
  const cleaned = String(email || '').trim().toLowerCase();
  const at = cleaned.lastIndexOf('@');
  if (at <= 0) return false;
  return cleaned.slice(at) === '@cambridge.edu.in';
}

function requireStudent(req, res) {
  if (!req.bb.user) {
    flash(req.bb.sess, 'Please sign in with your Cambridge student account to access this page.', 'warning');
    res.redirect(`/student/login?next=${encodeURIComponent(req.originalUrl)}`);
    return false;
  }
  if (req.bb.user.role !== 'user') {
    renderErrorPage(res, req.bb, 403, 'Student Portal Only', 'This page is reserved for students. Please log out of the librarian account before switching to a student account.');
    return false;
  }
  if (!isAllowedStudentEmail(req.bb.user.email)) {
    renderErrorPage(res, req.bb, 403, 'ACCESS RESTRICTED!', 'Sorry! BookBridge is exclusively available to students of Cambridge Institute of Technology (@cambridge.edu.in).');
    return false;
  }
  return true;
}

function requireAdmin(req, res) {
  if (!req.bb.user) {
    flash(req.bb.sess, 'Please sign in with the librarian account.', 'warning');
    res.redirect(`/librarian/login?next=${encodeURIComponent(req.originalUrl)}`);
    return false;
  }
  if (req.bb.user.role !== 'admin') {
    renderErrorPage(res, req.bb, 403, 'Access Restricted', 'You do not have permission to access this librarian resource.');
    return false;
  }
  return true;
}

function checkCsrfOrAbort(req, res) {
  if (!verifyCsrf(req, req.bb.sess)) {
    renderErrorPage(res, req.bb, 400, 'Bad Request', 'Invalid or expired form token. Please refresh and try again.');
    return false;
  }
  return true;
}

function handleUpload(fieldName) {
  return (req, res, next) => {
    upload.single(fieldName)(req, res, (err) => {
      if (err) req.uploadError = err.message || 'Invalid image upload.';
      next();
    });
  };
}

// ---------------------------------------------------------------------------
// Public CSE Library Routes
// ---------------------------------------------------------------------------
app.get('/', async (req, res, next) => {
  try {
    const data = await runBridge('home');
    const booksHtml = data.featured_books
      .map(
        (b) => `<article class="book-card">
          <a href="/books/${esc(b.book_id)}" class="book-cover-frame">${renderCoverHtml(b.title, b.author, b.category, b.cover_url, b.palette_bg, b.palette_ink)}</a>
          <div class="book-card-body">
            <div class="book-meta-line"><span>#${esc(b.book_id)}</span><span aria-hidden="true">&middot;</span><span class="status-text status-${esc(statusSlug(b.availability_status))}">${esc(b.availability_status)}</span></div>
            <h3 class="book-card-title"><a href="/books/${esc(b.book_id)}">${esc(b.title)}</a></h3>
            <p class="book-card-author">${esc(b.author)}</p>
            <div class="copy-meta-line"><span class="tabular">${esc(b.available_copies)}/${esc(b.total_copies)} copies</span></div>
            <div class="book-card-actions"><a href="/books/${esc(b.book_id)}" class="btn btn-secondary btn-sm">View Details</a></div>
          </div>
        </article>`,
      )
      .join('');

    const catsHtml = data.categories
      .map((cat, idx) => {
        const cnt = Number(data.category_counts[cat] || 0);
        return `<a href="/explore?category=${encodeURIComponent(cat)}" class="category-tile">
          <span class="category-tile-num">${String(idx + 1).padStart(2, '0')}</span>
          <span class="category-tile-name">${esc(cat)}</span>
          <span class="category-tile-count tabular">${cnt} ${cnt === 1 ? 'book' : 'books'}</span>
        </a>`;
      })
      .join('');

    const recentExHtml = data.recent_exchanges.length
      ? `<div class="mini-exchange-list">${data.recent_exchanges
          .map(
            (item) => `<article class="exchange-card-mini">
              <div class="book-meta-line"><span>${esc(item.category)}</span><span aria-hidden="true">&middot;</span><span>${esc(item.condition)}</span></div>
              <h4><a href="/exchange/${esc(item.listing_id)}">${esc(item.title)}</a></h4>
              <p>${esc(item.author)} &mdash; listed by ${esc(item.owner_name)}</p>
              <div style="margin-top:auto;"><a href="/exchange/${esc(item.listing_id)}" class="btn btn-secondary btn-sm">View Listing</a></div>
            </article>`,
          )
          .join('')}</div>`
      : '';

    const ctaThird = req.bb.user?.role === 'admin'
      ? '<a href="/librarian" class="btn btn-outline-light btn-lg">Librarian Dashboard</a>'
      : req.bb.user
        ? '<a href="/dashboard" class="btn btn-outline-light btn-lg">My Dashboard</a>'
        : '<a href="/librarian/login" class="btn btn-outline-light btn-lg">Librarian Login</a>';

    const bodyHtml = `
      <section class="hero">
        <img src="/static/images/cse_hero_library.jpg" alt="Computer Science and Engineering library shelves with textbooks" class="hero-bg">
        <div class="hero-scrim" aria-hidden="true"></div>
        <div class="container"><div class="hero-content">
          <div class="hero-brand-lockup">
            <h1 class="hero-project-title">BOOKBRIDGE</h1>
            <p class="hero-project-tagline">DIGITAL PUBLIC LIBRARY &amp; BOOK EXCHANGE SYSTEM</p>
            <p class="hero-subtitle">A CSE-focused platform for discovering, borrowing and exchanging technical books.</p>
          </div>
          <h2 class="hero-gateway-heading">Your Gateway to <em>Computer Science</em> Knowledge.</h2>
          <p class="hero-desc">Explore curated CSE textbooks across 13 core engineering subjects, check live physical copy availability, submit borrowing requests, and exchange technical books with fellow students.</p>
          <div class="hero-actions">
            <a href="/explore" class="btn btn-light btn-lg">Explore CSE Books</a>
            <a href="/exchange" class="btn btn-gold btn-lg">Book Exchange</a>
            ${ctaThird}
          </div>
        </div></div>
      </section>
      <section class="stats-strip" aria-label="CSE Library statistics"><div class="container"><div class="stats-grid">
        <div class="stat-cell"><span class="stat-num">${esc(data.stats.total_books)}</span><span class="stat-label">CSE Textbooks</span></div>
        <div class="stat-cell"><span class="stat-num">${esc(data.stats.registered_students)}</span><span class="stat-label">Registered Students</span></div>
        <div class="stat-cell"><span class="stat-num">${esc(data.stats.available_books)}</span><span class="stat-label">Available Titles</span></div>
        <div class="stat-cell"><span class="stat-num">${esc(data.stats.successful_exchanges)}</span><span class="stat-label">Completed Exchanges</span></div>
      </div></div></section>
      <section class="section"><div class="container">
        <div class="section-head">
          <div><span class="eyebrow">Core Curriculum</span><h2 class="section-title">Featured CSE Textbooks</h2><p class="section-lead">Essential references in programming, algorithms, operating systems, databases, networks, software engineering, architecture, and AI.</p></div>
          <a href="/explore" class="btn btn-secondary">Explore All Textbooks</a>
        </div>
        <div class="books-grid">${booksHtml}</div>
      </div></section>
      <section id="categories" class="section section-cream"><div class="container">
        <div class="section-head"><div><span class="eyebrow">13 Specialised Subjects</span><h2 class="section-title">CSE Book Categories</h2><p class="section-lead">Browse our textbook collection organized strictly around Computer Science and Engineering coursework.</p></div></div>
        <div class="categories-grid">${catsHtml}</div>
      </div></section>
      <section class="section"><div class="container">
        <div class="section-head"><div><span class="eyebrow">Clear Workflow</span><h2 class="section-title">How BookBridge CSE Works</h2><p class="section-lead">Separate, transparent workflows for librarian-managed textbook borrowing and student-to-student textbook exchange.</p></div></div>
        <div class="steps-grid">
          <div class="step-card"><div class="step-num">01</div><h3>Search CSE Textbooks</h3><p>Filter by title, author, Book ID, availability status, or any of the 13 CSE subject categories.</p></div>
          <div class="step-card"><div class="step-num">02</div><h3>Request &amp; Librarian Approval</h3><p>Students request a 14-day loan. The librarian approves, issues copies based on real inventory, and manages physical returns.</p></div>
          <div class="step-card"><div class="step-num">03</div><h3>Exchange With Peers</h3><p>List personal technical textbooks you finished, accept incoming swap offers, and confirm completion once exchanged.</p></div>
        </div>
      </div></section>
      <section class="section section-cream"><div class="container">
        <div class="split-feature">
          <div class="split-media"><img src="/static/images/community_exchange_readers.jpg" alt="Students exchanging CSE textbooks at a wooden table"></div>
          <div>
            <span class="eyebrow">Community CSE Book Exchange</span>
            <h2 class="section-title">Share Technical Textbooks With Classmates</h2>
            <p class="section-lead" style="margin-bottom:22px;">Finished a semester? List your clean CSE textbooks so juniors and peers can propose a direct swap — kept completely separate from official library loan records.</p>
            <div style="display:flex;gap:12px;flex-wrap:wrap;"><a href="/exchange" class="btn btn-primary">Browse Exchange Books</a><a href="/exchange/list" class="btn btn-secondary">List Your Textbook</a></div>
          </div>
        </div>
        ${recentExHtml}
      </div></section>
      <section class="section"><div class="container">${renderCollectionBox()}</div></section>`;

    res.send(renderLayout({ title: 'BookBridge — CSE Digital Library & Community Book Exchange', activePath: '/', user: req.bb.user, hasAdmin: data.has_admin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.get('/categories', async (req, res, next) => {
  try {
    const data = await runBridge('categories_meta');
    const catsHtml = data.categories
      .map((cat, idx) => {
        const cnt = Number(data.category_counts[cat] || 0);
        return `<a href="/explore?category=${encodeURIComponent(cat)}" class="category-tile">
          <span class="category-tile-num">${String(idx + 1).padStart(2, '0')}</span>
          <span class="category-tile-name">${esc(cat)}</span>
          <span class="category-tile-count tabular">${cnt} ${cnt === 1 ? 'book' : 'books'}</span>
        </a>`;
      })
      .join('');
    const bodyHtml = `
      <section class="page-banner"><div class="container">
        <span class="eyebrow">Subject Directory</span><h1>CSE Book Categories</h1>
        <p>Browse ${esc(data.total_books)} Computer Science and Engineering textbooks organized across ${data.categories.length} core disciplines (${esc(data.available_books)} titles currently available).</p>
      </div></section>
      <section class="section" style="padding-top:36px;"><div class="container">
        <div class="categories-grid">${catsHtml}</div>
        <div style="margin-top:34px;display:flex;gap:12px;flex-wrap:wrap;">
          <a href="/explore" class="btn btn-primary">Explore All Books</a>
          <a href="/borrow" class="btn btn-secondary">Borrow a Book</a>
        </div>
      </div></section>`;
    res.send(renderLayout({ title: 'Categories — BookBridge CSE', activePath: '/categories', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.get('/borrow', async (req, res, next) => {
  try {
    const preselect = Number(req.query.book_id || 0);
    const data = await runBridge('available_books');
    const csrf = req.bb.sess.csrf_token;
    const books = Array.isArray(data.books) ? data.books : [];
    const bookOpts = books
      .map((bk) => {
        const avail = Number(bk.available_copies ?? 0);
        const total = Number(bk.total_copies ?? avail);
        const disabled = avail <= 0 ? ' disabled' : '';
        const selected = preselect === Number(bk.book_id) ? ' selected' : '';
        return `<option value="${esc(bk.book_id)}" data-title="${esc(bk.title)}" data-author="${esc(bk.author)}" data-category="${esc(bk.category)}" data-available="${esc(avail)}" data-total="${esc(total)}"${selected}${disabled}>#${esc(bk.book_id)} — ${esc(bk.title)} (${esc(bk.author)}) [${esc(avail)}/${esc(total)} available]</option>`;
      })
      .join('');
    const bookCards = books
      .map((bk) => {
        const avail = Number(bk.available_copies ?? 0);
        const total = Number(bk.total_copies ?? avail);
        const isSelected = preselect === Number(bk.book_id);
        const cls = `borrow-book-option${isSelected ? ' is-selected' : ''}${avail <= 0 ? ' is-unavailable' : ''}`;
        const statusCls = avail > 0 ? 'status-available' : 'status-unavailable';
        const statusText = avail > 0 ? `${esc(avail)}/${esc(total)} available` : 'Unavailable';
        const pickLabel = isSelected ? 'Selected' : (avail > 0 ? 'Select' : 'Out of stock');
        return `<button type="button" class="${cls}" data-book-id="${esc(bk.book_id)}" aria-selected="${isSelected ? 'true' : 'false'}"${avail <= 0 ? ' disabled' : ''}>
          <span class="borrow-book-main">
            <strong class="borrow-book-title">${esc(bk.title)}</strong>
            <span class="borrow-book-author">${esc(bk.author)} &middot; ${esc(bk.category)} &middot; #${esc(bk.book_id)}</span>
          </span>
          <span class="borrow-book-side">
            <span class="status-text ${statusCls} tabular">${statusText}</span>
            <span class="borrow-pick-label">${pickLabel}</span>
          </span>
        </button>`;
      })
      .join('');
    const durOpts = data.allowed_durations
      .map((d) => `<option value="${d}"${d === 14 ? ' selected' : ''}>${d} days</option>`)
      .join('');
    const countWord = books.length === 1 ? 'book' : 'books';
    const textWord = books.length === 1 ? 'textbook' : 'textbooks';
    let formArea = '';
    if (req.bb.user && req.bb.user.role === 'admin') {
      formArea = `<div class="panel"><h2>Librarian Account Active</h2><p style="color:var(--ink-soft);">Borrowing requests are submitted by registered Cambridge students only. Review student requests from the Librarian Console.</p><a href="/librarian?section=borrow-requests" class="btn btn-primary">Open Borrow Requests</a></div>`;
    } else if (!req.bb.user) {
      formArea = `<div class="panel"><h2>Student Login Required</h2><p style="color:var(--ink-soft);margin-bottom:16px;">Sign in with your official <strong>@cambridge.edu.in</strong> college email address to submit a book borrowing request.</p><div style="display:flex;gap:10px;flex-wrap:wrap;"><a href="/student/login?next=${encodeURIComponent('/borrow')}" class="btn btn-primary">Student Login</a><a href="/student/register?next=${encodeURIComponent('/borrow')}" class="btn btn-secondary">Student Register</a></div></div>`;
    } else if (books.length === 0) {
      formArea = `<div class="panel"><div class="panel-head"><h2>Submit Borrow Request</h2><span class="borrow-catalog-badge tabular" id="borrowCatalogBadge">0 books in catalogue</span></div>
        <div class="empty-state" style="padding:36px 20px;"><h3>No CSE textbooks in the catalogue yet</h3><p>The library catalogue currently has no books available to borrow. Please check back later or visit <a href="/explore"><strong>Explore Books</strong></a>.</p></div></div>`;
    } else {
      formArea = `<div class="panel"><div class="panel-head"><h2>Submit Borrow Request</h2><span class="borrow-catalog-badge tabular" id="borrowCatalogBadge">${books.length} ${countWord} in catalogue</span></div>
        <form id="borrowRequestForm" method="post" action="/borrow" class="form-stack">
          <input type="hidden" name="csrf_token" value="${esc(csrf)}">
          <div class="field">
            <label for="borrowSearchInput">Search CSE Textbooks</label>
            <div class="search-field-wrap">
              <input id="borrowSearchInput" type="search" class="input" placeholder="Search by book title or author..." autocomplete="off" aria-describedby="borrowSearchStatus">
              <button type="button" id="borrowSearchClear" class="search-clear-btn" aria-label="Clear book search" hidden>&times;</button>
            </div>
            <div class="borrow-results-meta">
              <span id="borrowSearchStatus" class="field-hint" aria-live="polite">Showing ${books.length} CSE ${textWord} from the library catalogue.</span>
              <span id="borrowSearchLoading" class="borrow-loading" hidden>Loading books&hellip;</span>
            </div>
            <div id="borrowSearchError" class="borrow-error" role="alert" hidden></div>
          </div>
          <div class="field">
            <label for="borrowBookSelect">Select CSE Textbook *</label>
            <select id="borrowBookSelect" name="book_id" class="select" required>
              <option value="">Choose a textbook from the library catalogue</option>
              ${bookOpts}
            </select>
            <div id="borrowSelectedSummary" class="borrow-selected-summary" hidden aria-live="polite"></div>
          </div>
          <div class="field">
            <span class="borrow-list-label">Quick Select from Catalogue</span>
            <div id="borrowBookResults" class="borrow-book-list" role="listbox" aria-label="Matching CSE textbooks">${bookCards}</div>
          </div>
          <div class="form-row-2">
            <div class="field"><label for="borrowDurationSelect">Preferred Borrowing Duration *</label><select id="borrowDurationSelect" name="duration_days" class="select duration-select" required>${durOpts}</select><span class="field-hint">The librarian may approve or adjust this duration before issuing.</span></div>
            <div class="field"><label for="borrowNotesInput">Additional Notes (optional)</label><input id="borrowNotesInput" type="text" name="notes" class="input" maxlength="400" placeholder="Course lab, exam prep, or preferred pickup note"></div>
          </div>
          <div><button type="submit" id="borrowSubmitBtn" class="btn btn-primary btn-lg">Submit Borrow Request</button></div>
        </form>
      </div>`;
    }
    const bodyHtml = `
      <section class="page-banner"><div class="container">
        <span class="eyebrow">Physical Library Borrowing</span><h1>Borrow a Book</h1>
        <p>Choose an available CSE textbook and your preferred loan duration (7, 14, 21, or 30 days). Once approved, collect the physical copy from the college library.</p>
      </div></section>
      <section class="section" style="padding-top:36px;"><div class="container" style="max-width:860px;">
        ${renderCollectionBox(true)}
        <div style="margin-top:22px;">${formArea}</div>
      </div></section>`;
    res.send(renderLayout({ title: 'Borrow Book — BookBridge CSE', activePath: '/borrow', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.post('/borrow', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('borrow_book', {
      book_id: req.body.book_id || '',
      duration_days: req.body.duration_days || '14',
      notes: req.body.notes || '',
      user_id: req.bb.user.user_id,
    });
    flash(req.bb.sess, result.message || 'Could not submit borrow request.', result.ok ? 'success' : 'error');
    return res.redirect(result.ok ? '/my-books' : '/borrow');
  } catch (err) { next(err); }
});

app.get('/explore', async (req, res, next) => {
  try {
    const q = String(req.query.q || '').trim();
    const category = String(req.query.category || '').trim();
    const availability = String(req.query.availability || '').trim();
    const sort = String(req.query.sort || 'az').trim();
    const data = await runBridge('list_books', { q, category, availability, sort });

    const catOptions = data.categories.map((c) => `<option value="${esc(c)}"${category === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
    const availOptions = data.availability_statuses.map((s) => `<option value="${esc(s)}"${availability === s ? ' selected' : ''}>${esc(s)}</option>`).join('');

    const gridHtml = data.books
      .map((b) => `<article class="book-card">
          <a href="${esc(b.detail_url)}" class="book-cover-frame">${renderCoverHtml(b.title, b.author, b.category, b.cover_url, b.palette_bg, b.palette_ink)}</a>
          <div class="book-card-body">
            <div class="book-meta-line"><span>#${esc(b.book_id)}</span><span aria-hidden="true">&middot;</span><span class="status-text status-${esc(statusSlug(b.availability_status))}">${esc(b.availability_status)}</span></div>
            <h3 class="book-card-title"><a href="${esc(b.detail_url)}">${esc(b.title)}</a></h3>
            <p class="book-card-author">${esc(b.author)}</p>
            <div class="copy-meta-line"><span class="tabular">${esc(b.available_copies)}/${esc(b.total_copies)} copies available</span></div>
            <div class="book-card-actions">
              <a href="${esc(b.detail_url)}" class="btn btn-secondary btn-sm">View Details</a>
              ${Number(b.available_copies) > 0 ? `<a href="${esc(b.detail_url)}" class="btn btn-primary btn-sm">Request Borrow</a>` : '<span class="btn btn-ghost btn-sm" aria-disabled="true">Unavailable</span>'}
            </div>
          </div>
        </article>`)
      .join('');

    const bodyHtml = `
      <section class="page-banner"><div class="container">
        <span class="eyebrow">CSE Textbook Catalogue</span><h1>Explore CSE Books</h1>
        <p>Search by title, author, category, or Book ID. Check real-time copy counts and submit a 14-day borrowing request.</p>
      </div></section>
      <section class="section" style="padding-top:36px;"><div class="container">
        <form id="exploreFilterForm" class="filter-panel" method="get" action="/explore"><div class="filter-grid">
          <div class="field"><label for="exploreSearchInput">Search Textbooks</label><div class="search-field-wrap"><input id="exploreSearchInput" type="search" name="q" value="${esc(q)}" class="input" placeholder="Title, author, category, or Book ID..." autocomplete="off"><button type="button" id="exploreSearchClear" class="search-clear-btn" aria-label="Clear search"${q ? '' : ' hidden'}>&times;</button></div></div>
          <div class="field"><label for="exploreCategorySelect">CSE Category</label><select id="exploreCategorySelect" name="category" class="select"><option value="">All 13 Categories</option>${catOptions}</select></div>
          <div class="field"><label for="exploreAvailabilitySelect">Availability</label><select id="exploreAvailabilitySelect" name="availability" class="select"><option value="">Any Status</option>${availOptions}</select></div>
          <div class="field"><label for="exploreSortSelect">Sort By</label><select id="exploreSortSelect" name="sort" class="select">
            <option value="az"${sort === 'az' ? ' selected' : ''}>Title (A–Z)</option>
            <option value="za"${sort === 'za' ? ' selected' : ''}>Title (Z–A)</option>
            <option value="id"${sort === 'id' ? ' selected' : ''}>Book ID</option>
            <option value="newest"${sort === 'newest' ? ' selected' : ''}>Recently Added</option>
            <option value="year"${sort === 'year' ? ' selected' : ''}>Publication Year</option>
          </select></div>
          <div><button type="submit" class="btn btn-primary" style="width:100%;">Search</button></div>
        </div></form>
        <div class="results-bar"><span id="exploreResultsCount" class="tabular">${data.count} ${data.count === 1 ? 'textbook' : 'textbooks'} found</span><button type="button" id="resetFiltersBtn" class="btn btn-secondary btn-sm">Clear Filters</button></div>
        <div id="exploreBooksGrid" class="books-grid"${data.books.length ? '' : ' hidden'}>${gridHtml}</div>
        <div id="exploreEmptyState" class="empty-state"${data.books.length ? ' hidden' : ''}><h3>No CSE textbooks match your filters</h3><p>Try clearing your search query or choosing another category.</p></div>
      </div></section>`;

    res.send(renderLayout({ title: 'Explore CSE Books — BookBridge', activePath: '/explore', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.get('/api/books', async (req, res, next) => {
  try {
    const data = await runBridge('list_books', { q: String(req.query.q || '').trim(), category: String(req.query.category || '').trim(), availability: String(req.query.availability || '').trim(), sort: String(req.query.sort || 'az').trim() });
    res.json({ count: data.count, books: data.books });
  } catch (err) { next(err); }
});

app.get('/books/:bookId', async (req, res, next) => {
  try {
    const bookId = Number(req.params.bookId);
    if (!Number.isInteger(bookId) || bookId <= 0) return renderErrorPage(res, req.bb, 404, 'Page Not Found', 'The requested textbook could not be found.');
    const data = await runBridge('book_details', { book_id: bookId, user_id: req.bb.user?.user_id || null });
    if (data.error === 'not_found') return renderErrorPage(res, req.bb, 404, 'Page Not Found', 'The requested textbook could not be found.');
    const b = data.book;
    const ab = data.active_borrowing;
    const csrf = req.bb.sess.csrf_token;
    const durOpts = (data.allowed_durations || ALLOWED_DURATIONS)
      .map((d) => `<option value="${d}"${d === 14 ? ' selected' : ''}>${d} days</option>`)
      .join('');
    let actionHtml = '';
    if (req.bb.user && req.bb.user.role === 'admin') {
      actionHtml = `<h3>Librarian View</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">Librarian accounts manage catalogue copies and approve student borrow requests rather than submitting personal loan requests.</p><a href="/librarian?section=availability" class="btn btn-primary btn-sm">Manage Availability</a>`;
    } else if (ab) {
      actionHtml = `<h3>Active Borrowing Record</h3><p style="margin-bottom:14px;">You already have request <strong class="tabular">#${esc(ab.borrowing_id)}</strong> with status <strong class="status-text status-${esc(statusSlug(ab.status))}">${esc(ab.status)}</strong>${ab.approved_duration_days ? ` (${esc(ab.approved_duration_days)} days)` : ab.requested_duration_days ? ` (${esc(ab.requested_duration_days)} days requested)` : ''}${ab.due_date ? ` &middot; due <span class="tabular">${esc(ab.due_date)}</span>` : ''}.</p><a href="/my-books" class="btn btn-primary btn-sm">Open My Books</a>`;
    } else if (Number(b.available_copies) > 0) {
      if (req.bb.user) {
        actionHtml = `<h3>Request to Borrow</h3><p style="font-size:0.9rem;color:var(--ink-soft);margin-bottom:14px;">Select your preferred loan duration. The librarian reviews availability and confirms your final approved duration and pickup details by email.</p>
          <form method="post" action="/books/${esc(b.book_id)}/borrow" class="form-stack"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
            <div class="form-row-2">
              <div class="field"><label for="borrowDuration">Borrowing Duration *</label><select id="borrowDuration" name="duration_days" class="select duration-select" required>${durOpts}</select></div>
              <div class="field"><label for="borrowNotes">Notes (optional)</label><input id="borrowNotes" type="text" name="notes" class="input" maxlength="400" placeholder="Course lab, exam prep, or pickup note"></div>
            </div>
            <div><button type="submit" class="btn btn-primary">Request to Borrow</button></div>
          </form>`;
      } else {
        const nextUrl = encodeURIComponent(`/books/${b.book_id}`);
        actionHtml = `<h3>Ready to Borrow?</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">Sign in with your official <strong>@cambridge.edu.in</strong> student account to request this CSE textbook.</p><div style="display:flex;gap:10px;flex-wrap:wrap;"><a href="/student/login?next=${nextUrl}" class="btn btn-primary">Student Login</a><a href="/student/register?next=${nextUrl}" class="btn btn-secondary">Student Register</a></div>`;
      }
    } else {
      actionHtml = `<h3>Currently Unavailable</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">No physical copies are currently on the shelf. Check the student exchange for peer copies.</p><a href="/exchange?q=${encodeURIComponent(b.title)}" class="btn btn-secondary btn-sm">Check CSE Exchange</a>`;
    }

    const relatedHtml = data.related_books.length
      ? `<div style="margin-top:64px;"><div class="section-head"><div><span class="eyebrow">More in ${esc(b.category)}</span><h2 class="section-title">Related Textbooks</h2></div></div><div class="books-grid">${data.related_books.map((r) => `<article class="book-card"><a href="/books/${esc(r.book_id)}" class="book-cover-frame">${renderCoverHtml(r.title, r.author, r.category, r.cover_url, r.palette_bg, r.palette_ink)}</a><div class="book-card-body"><h3 class="book-card-title"><a href="/books/${esc(r.book_id)}">${esc(r.title)}</a></h3><p class="book-card-author">${esc(r.author)}</p><div class="book-card-actions"><a href="/books/${esc(r.book_id)}" class="btn btn-secondary btn-sm">View Details</a></div></div></article>`).join('')}</div></div>`
      : '';

    const bodyHtml = `<section class="section" style="padding-top:34px;"><div class="container">
      <nav class="breadcrumb" aria-label="Breadcrumb"><a href="/">Home</a><span>/</span><a href="/explore">Explore Books</a><span>/</span><a href="/explore?category=${encodeURIComponent(b.category)}">${esc(b.category)}</a><span>/</span><span>${esc(b.title)}</span></nav>
      <div class="detail-grid">
        <div class="detail-cover">${renderCoverHtml(b.title, b.author, b.category, b.cover_url, b.palette_bg, b.palette_ink, false)}</div>
        <div>
          <span class="eyebrow">Book #${esc(b.book_id)} &middot; ${esc(b.category)}</span>
          <h1 class="detail-title">${esc(b.title)}</h1>
          <p class="detail-author">by ${esc(b.author)}</p>
          <p style="font-size:1.02rem;line-height:1.7;">${esc(b.description)}</p>
          <div class="detail-specs">
            <div><span class="spec-label">Availability</span><span class="spec-value status-text status-${esc(statusSlug(b.availability_status))}">${esc(b.availability_status)}</span></div>
            <div><span class="spec-label">Copies Available</span><span class="spec-value tabular">${esc(b.available_copies)} of ${esc(b.total_copies)}</span></div>
            <div><span class="spec-label">Publisher</span><span class="spec-value">${esc(b.publisher || '—')}</span></div>
            <div><span class="spec-label">Publication Year</span><span class="spec-value tabular">${esc(b.publication_year || '—')}</span></div>
            <div><span class="spec-label">ISBN</span><span class="spec-value tabular">${esc(b.isbn || '—')}</span></div>
            <div><span class="spec-label">Loan Duration</span><span class="spec-value">7, 14, 21, or 30 days</span></div>
          </div>
          ${renderCollectionBox(true)}
          <div class="action-panel" style="margin-top:18px;">${actionHtml}</div>
        </div>
      </div>${relatedHtml}
    </div></section>`;
    res.send(renderLayout({ title: `${b.title} — BookBridge CSE`, activePath: '/explore', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.post('/books/:bookId/borrow', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const bookId = Number(req.params.bookId);
    const result = await runBridge('borrow_book', {
      book_id: bookId,
      user_id: req.bb.user.user_id,
      duration_days: req.body.duration_days || '14',
      notes: req.body.notes || '',
    });
    flash(req.bb.sess, result.message || 'Could not submit request.', result.ok ? 'success' : 'error');
    return res.redirect(result.ok ? '/my-books' : `/books/${bookId}`);
  } catch (err) { next(err); }
});

// ---------------------------------------------------------------------------
// Community CSE Exchange Routes
// ---------------------------------------------------------------------------
app.get('/exchange', async (req, res, next) => {
  try {
    const q = String(req.query.q || '').trim();
    const category = String(req.query.category || '').trim();
    const condition = String(req.query.condition || '').trim();
    const data = await runBridge('exchange_list', { q, category, condition });
    const catOpts = data.categories.map((c) => `<option value="${esc(c)}"${category === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
    const condOpts = data.conditions.map((c) => `<option value="${esc(c)}"${condition === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
    const cardsHtml = data.listings
      .map((item) => {
        const isOwn = req.bb.user && Number(req.bb.user.user_id) === Number(item.user_id);
        return `<article class="book-card">
          <a href="/exchange/${esc(item.listing_id)}" class="book-cover-frame">${renderCoverHtml(item.title, item.author, item.category, item.cover_url, item.palette_bg, item.palette_ink)}</a>
          <div class="book-card-body">
            <div class="book-meta-line"><span>${esc(item.category)}</span><span aria-hidden="true">&middot;</span><span>${esc(item.condition)}</span></div>
            <h3 class="book-card-title"><a href="/exchange/${esc(item.listing_id)}">${esc(item.title)}</a></h3>
            <p class="book-card-author">${esc(item.author)}</p>
            <div class="copy-meta-line"><span>Shared by ${esc(item.owner_name)}</span></div>
            <div class="book-card-actions"><a href="/exchange/${esc(item.listing_id)}" class="btn ${isOwn ? 'btn-ghost' : 'btn-primary'} btn-sm">${isOwn ? 'Your Listing' : 'Request Exchange'}</a></div>
          </div>
        </article>`;
      })
      .join('');
    const bodyHtml = `
      <section class="page-banner"><div class="container"><div class="banner-row">
        <div><span class="eyebrow">Peer-to-Peer CSE Sharing</span><h1>CSE Book Exchange</h1><p>Browse technical textbooks shared by classmates, offer one from your own shelf, and confirm together after the physical swap.</p></div>
        <div><a href="/exchange/list" class="btn btn-primary btn-lg">List Your Textbook</a></div>
      </div></div></section>
      <section class="section" style="padding-top:36px;"><div class="container">
        <form class="filter-panel" method="get" action="/exchange"><div class="filter-grid filter-grid-exchange">
          <div class="field"><label for="exchangeSearch">Search Textbooks</label><input id="exchangeSearch" type="search" name="q" value="${esc(q)}" class="input" placeholder="Title, author, or CSE category"></div>
          <div class="field"><label for="exchangeCategory">CSE Category</label><select id="exchangeCategory" name="category" class="select"><option value="">All Categories</option>${catOpts}</select></div>
          <div class="field"><label for="exchangeCondition">Condition</label><select id="exchangeCondition" name="condition" class="select"><option value="">Any Condition</option>${condOpts}</select></div>
          <div style="display:flex;gap:8px;"><button type="submit" class="btn btn-primary">Filter</button><a href="/exchange" class="btn btn-secondary">Clear</a></div>
        </div></form>
        <div class="results-bar"><span class="tabular">${data.listings.length} ${data.listings.length === 1 ? 'listing' : 'listings'} available</span><a href="/my-exchange">Manage My Exchanges &rarr;</a></div>
        ${data.listings.length ? `<div class="books-grid">${cardsHtml}</div>` : '<div class="empty-state"><h3>No CSE exchange listings match right now</h3><p>Clear your filters or share a textbook from your shelf.</p><div style="margin-top:16px;"><a href="/exchange/list" class="btn btn-primary">List Your Textbook</a></div></div>'}
      </div></section>`;
    res.send(renderLayout({ title: 'CSE Book Exchange — BookBridge', activePath: '/exchange', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

function renderExchangeNewForm(csrf, categories, conditions, form = {}) {
  const catOpts = categories.map((c) => `<option value="${esc(c)}"${form.category === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
  const condOpts = conditions.map((c) => `<option value="${esc(c)}"${(form.condition || 'Good') === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
  return `<section class="page-banner"><div class="container"><span class="eyebrow">CSE Book Exchange</span><h1>List a CSE Textbook for Exchange</h1><p>Share details about a technical textbook from your personal shelf so fellow students can propose a trade.</p></div></section>
  <section class="section" style="padding-top:36px;"><div class="container" style="max-width:740px;"><div class="panel">
    <form method="post" action="/exchange/list" enctype="multipart/form-data" class="form-stack">
      <input type="hidden" name="csrf_token" value="${esc(csrf)}">
      <div class="form-row-2">
        <div class="field"><label for="exTitle">Book Title *</label><input id="exTitle" type="text" name="title" class="input" required maxlength="180" value="${esc(form.title || '')}" placeholder="e.g., Clean Code"></div>
        <div class="field"><label for="exAuthor">Author *</label><input id="exAuthor" type="text" name="author" class="input" required maxlength="140" value="${esc(form.author || '')}" placeholder="e.g., Robert C. Martin"></div>
      </div>
      <div class="form-row-2">
        <div class="field"><label for="exCategory">CSE Category *</label><select id="exCategory" name="category" class="select" required><option value="">Choose a CSE category</option>${catOpts}</select></div>
        <div class="field"><label for="exCondition">Book Condition *</label><select id="exCondition" name="condition" class="select" required>${condOpts}</select></div>
      </div>
      <div class="field"><label for="exDesc">Description *</label><textarea id="exDesc" name="description" class="textarea" required maxlength="1500" placeholder="Edition notes, highlights, or condition details">${esc(form.description || '')}</textarea></div>
      <div class="field"><label for="exPref">Preferred Exchange Book (optional)</label><input id="exPref" type="text" name="preferred_exchange" class="input" maxlength="200" value="${esc(form.preferred_exchange || '')}" placeholder="e.g., Operating System Concepts or Grokking Algorithms"></div>
      <div class="field"><label for="exImage">Book Cover (optional, PNG/JPG/WEBP up to 5 MB)</label><input id="exImage" type="file" name="image" class="input" accept=".png,.jpg,.jpeg,.webp" data-preview-target="exchangeCoverPreview"><img id="exchangeCoverPreview" class="upload-preview" alt="Selected cover preview" hidden></div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;"><button type="submit" class="btn btn-primary btn-lg">Publish Exchange Listing</button><a href="/exchange" class="btn btn-secondary btn-lg">Cancel</a></div>
    </form>
  </div></div></section>`;
}

app.get('/exchange/list', async (req, res, next) => {
  try {
    if (!requireStudent(req, res)) return;
    const meta = await runBridge('meta');
    res.send(renderLayout({ title: 'List Textbook — BookBridge Exchange', activePath: '/exchange', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderExchangeNewForm(req.bb.sess.csrf_token, meta.categories, meta.conditions) }));
  } catch (err) { next(err); }
});

app.post('/exchange/list', handleUpload('image'), async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    if (req.uploadError) {
      flash(req.bb.sess, req.uploadError, 'error');
      const meta = await runBridge('meta');
      return res.status(400).send(renderLayout({ title: 'List Textbook — BookBridge Exchange', activePath: '/exchange', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderExchangeNewForm(req.bb.sess.csrf_token, meta.categories, meta.conditions, req.body || {}) }));
    }
    const result = await runBridge('exchange_create', { user_id: req.bb.user.user_id, ...req.body, image_name: req.file?.originalname || '', image_b64: req.file ? req.file.buffer.toString('base64') : '' });
    if (result.ok) { flash(req.bb.sess, result.message, 'success'); return res.redirect(`/exchange/${result.listing_id}`); }
    flash(req.bb.sess, result.message || 'Could not publish listing.', 'error');
    const meta = await runBridge('meta');
    return res.status(400).send(renderLayout({ title: 'List Textbook — BookBridge Exchange', activePath: '/exchange', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderExchangeNewForm(req.bb.sess.csrf_token, meta.categories, meta.conditions, req.body || {}) }));
  } catch (err) { next(err); }
});

app.get('/exchange/:listingId', async (req, res, next) => {
  try {
    const lid = Number(req.params.listingId);
    if (!Number.isInteger(lid) || lid <= 0) return renderErrorPage(res, req.bb, 404, 'Listing Not Found', 'This exchange listing could not be found.');
    const data = await runBridge('exchange_details', { listing_id: lid, user_id: req.bb.user?.user_id || null });
    if (data.error === 'not_found') return renderErrorPage(res, req.bb, 404, 'Listing Not Found', 'This exchange listing could not be found.');
    const l = data.listing;
    const csrf = req.bb.sess.csrf_token;
    const isAdmin = req.bb.user?.role === 'admin';
    const isOwner = req.bb.user && Number(req.bb.user.user_id) === Number(l.user_id);
    let actionHtml = '';
    if (isAdmin) {
      actionHtml = `<h3>Librarian Moderation View</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">Student exchange proposals are reserved for registered Cambridge students. Moderate flagged listings in the Librarian Console.</p><a href="/librarian?section=exchanges" class="btn btn-primary btn-sm">Open Exchange Moderation</a>`;
    } else if (isOwner) {
      actionHtml = `<h3>This Is Your Listing</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">Review incoming offers and confirm completed exchanges from your dashboard.</p><a href="/my-exchange" class="btn btn-primary btn-sm">Open My Exchange</a>`;
    } else if (data.existing_request) {
      actionHtml = `<h3>Exchange Request Sent</h3><p style="margin-bottom:14px;">Your request status is <strong class="status-text status-${esc(statusSlug(data.existing_request.status))}">${esc(data.existing_request.status)}</strong>.</p><a href="/my-exchange" class="btn btn-primary btn-sm">Track in My Exchange</a>`;
    } else if (l.status !== 'Available') {
      actionHtml = `<h3>No Longer Available</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin:0;">This textbook is reserved in another swap or has already been exchanged.</p>`;
    } else if (!req.bb.user) {
      const nextUrl = encodeURIComponent(`/exchange/${l.listing_id}`);
      actionHtml = `<h3>Interested in This Textbook?</h3><p style="font-size:0.92rem;color:var(--ink-soft);margin-bottom:14px;">Sign in to send an exchange proposal to ${esc(l.owner_name)}.</p><div style="display:flex;gap:10px;flex-wrap:wrap;"><a href="/student/login?next=${nextUrl}" class="btn btn-primary">Student Login</a><a href="/student/register?next=${nextUrl}" class="btn btn-secondary">Student Register</a></div>`;
    } else {
      const myOpts = data.my_listings.map((m) => `<option value="${esc(m.listing_id)}">${esc(m.title)} — ${esc(m.author)} (${esc(m.condition)})</option>`).join('');
      actionHtml = `<h3>Request an Exchange</h3><form method="post" action="/exchange/${esc(l.listing_id)}" class="form-stack"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
        <div class="field"><label for="offeredBook">Offer One of Your Textbooks (optional)</label><select id="offeredBook" name="offered_book_id" class="select"><option value="">No specific listing attached yet</option>${myOpts}</select></div>
        <div class="field"><label for="exchangeMsg">Message to ${esc(l.owner_name)}</label><textarea id="exchangeMsg" name="message" class="textarea" maxlength="600" placeholder="Hi! I would love to swap textbooks after classes."></textarea></div>
        <div><button type="submit" class="btn btn-primary">Send Exchange Request</button></div></form>`;
    }
    const reportHtml = req.bb.user && !isOwner && !isAdmin
      ? `<details style="margin-top:20px;border:1px solid var(--border);border-radius:var(--radius-sm);padding:12px 16px;background:var(--surface);"><summary style="cursor:pointer;font-size:0.86rem;font-weight:600;color:var(--ink-soft);">Report this listing for librarian review</summary><form method="post" action="/exchange/${esc(l.listing_id)}/report" class="form-stack" style="margin-top:12px;"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><div class="field"><label for="reportReason">Reason</label><input id="reportReason" type="text" name="reason" class="input" maxlength="300" required></div><div><button type="submit" class="btn btn-secondary btn-sm">Submit Report</button></div></form></details>`
      : '';
    const bodyHtml = `<section class="section" style="padding-top:34px;"><div class="container">
      <nav class="breadcrumb" aria-label="Breadcrumb"><a href="/">Home</a><span>/</span><a href="/exchange">Book Exchange</a><span>/</span><span>${esc(l.title)}</span></nav>
      <div class="detail-grid">
        <div class="detail-cover">${renderCoverHtml(l.title, l.author, l.category, l.cover_url, l.palette_bg, l.palette_ink, false)}</div>
        <div><span class="eyebrow">CSE Exchange &middot; ${esc(l.category)}</span><h1 class="detail-title">${esc(l.title)}</h1><p class="detail-author">by ${esc(l.author)}</p><p style="font-size:1.02rem;line-height:1.7;">${esc(l.description)}</p>
          <div class="detail-specs">
            <div><span class="spec-label">Shared By</span><span class="spec-value">${esc(l.owner_name)}</span></div>
            <div><span class="spec-label">Condition</span><span class="spec-value">${esc(l.condition)}</span></div>
            <div><span class="spec-label">Status</span><span class="spec-value status-text status-${esc(statusSlug(l.status))}">${esc(l.status)}</span></div>
            <div><span class="spec-label">Preferred Exchange</span><span class="spec-value">${esc(l.preferred_exchange || 'Open to offers')}</span></div>
          </div><div class="action-panel">${actionHtml}</div>${reportHtml}
        </div>
      </div>
    </div></section>`;
    res.send(renderLayout({ title: `${l.title} — BookBridge Exchange`, activePath: '/exchange', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.post('/exchange/:listingId', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const lid = Number(req.params.listingId);
    const result = await runBridge('exchange_request', { listing_id: lid, user_id: req.bb.user.user_id, offered_book_id: req.body.offered_book_id || '', message: req.body.message || '' });
    if (result.status === 403) return renderErrorPage(res, req.bb, 403, 'Access Restricted', result.message);
    flash(req.bb.sess, result.message || 'Could not send request.', result.ok ? 'success' : 'error');
    return res.redirect(result.ok ? '/my-exchange' : `/exchange/${lid}`);
  } catch (err) { next(err); }
});

app.post('/exchange/:listingId/report', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const lid = Number(req.params.listingId);
    const result = await runBridge('exchange_report', { listing_id: lid, user_id: req.bb.user.user_id, reason: req.body.reason || '' });
    flash(req.bb.sess, result.message || 'Could not report listing.', result.ok ? 'success' : 'error');
    return res.redirect(`/exchange/${lid}`);
  } catch (err) { next(err); }
});

app.post('/exchange/requests/:requestId/respond', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('exchange_respond', { request_id: Number(req.params.requestId), user_id: req.bb.user.user_id, action: req.body.action || '' });
    if (result.status === 403) return renderErrorPage(res, req.bb, 403, 'Access Restricted', result.message);
    flash(req.bb.sess, result.message || 'Could not update request.', result.ok ? 'success' : 'error');
    return res.redirect('/my-exchange');
  } catch (err) { next(err); }
});

app.post('/exchange/requests/:requestId/confirm', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('exchange_confirm', { request_id: Number(req.params.requestId), user_id: req.bb.user.user_id });
    if (result.status === 403) return renderErrorPage(res, req.bb, 403, 'Access Restricted', result.message);
    flash(req.bb.sess, result.message || 'Could not confirm exchange.', result.ok ? 'success' : 'error');
    return res.redirect('/my-exchange');
  } catch (err) { next(err); }
});

// ---------------------------------------------------------------------------
// Separate Student & Librarian Authentication Routes
// ---------------------------------------------------------------------------
function renderStudentRegisterForm(csrf, form = {}) {
  return `<div class="auth-wrap" style="max-width:540px;"><div class="auth-card">
    <span class="eyebrow">Cambridge Institute of Technology</span><h1>Student Registration</h1>
    <p class="auth-sub">Exclusively for students with an official <strong>@cambridge.edu.in</strong> college email address. Register to start using BookBridge immediately.</p>
    <form method="post" action="/student/register" class="form-stack">
      <input type="hidden" name="csrf_token" value="${esc(csrf)}">
      <div class="field"><label for="regName">Full Name *</label><input id="regName" type="text" name="full_name" class="input" required minlength="2" maxlength="120" value="${esc(form.full_name || '')}" placeholder="Your full name"></div>
      <div class="field"><label for="regEmail">Official College Email *</label><input id="regEmail" type="email" name="email" class="input" required maxlength="160" autocomplete="email" value="${esc(form.email || '')}" placeholder="yourname@cambridge.edu.in"><span class="field-hint">Only <strong>@cambridge.edu.in</strong> addresses are permitted.</span></div>
      <div class="field"><label for="regPhone">Phone Number (optional)</label><input id="regPhone" type="tel" name="phone" class="input" maxlength="20" value="${esc(form.phone || '')}" placeholder="+91 98765 43210"></div>
      <div class="form-row-2">
        <div class="field"><label for="regPassword">Password *</label><input id="regPassword" type="password" name="password" class="input" required minlength="8" autocomplete="new-password" placeholder="At least 8 characters"></div>
        <div class="field"><label for="regConfirm">Confirm Password *</label><input id="regConfirm" type="password" name="confirm_password" class="input" required minlength="8" autocomplete="new-password" placeholder="Repeat password"></div>
      </div>
      <button type="submit" class="btn btn-primary btn-lg" style="width:100%;">Register as Student</button>
    </form>
    <div class="auth-footer">Already registered? <a href="/student/login"><strong>Student Login</strong></a></div>
  </div></div>`;
}

function renderStudentLoginForm(csrf, email = '') {
  return `<div class="auth-wrap"><div class="auth-card">
    <span class="eyebrow">Student Portal</span><h1>Student Login</h1>
    <p class="auth-sub">Sign in with your official <strong>@cambridge.edu.in</strong> student account to borrow textbooks and exchange books.</p>
    <form method="post" action="/student/login" class="form-stack">
      <input type="hidden" name="csrf_token" value="${esc(csrf)}">
      <div class="field"><label for="studentEmail">Official College Email</label><input id="studentEmail" type="email" name="email" class="input" required autocomplete="email" value="${esc(email)}" placeholder="yourname@cambridge.edu.in"></div>
      <div class="field"><label for="studentPassword">Password</label><input id="studentPassword" type="password" name="password" class="input" required autocomplete="current-password" placeholder="Enter your password"></div>
      <button type="submit" class="btn btn-primary btn-lg" style="width:100%;">Sign In as Student</button>
    </form>
    <div class="auth-footer">New Cambridge student? <a href="/student/register"><strong>Create a student account</strong></a><div style="margin-top:10px;font-size:0.84rem;">Library staff? <a href="/librarian/login">Go to Librarian Login</a></div></div>
  </div></div>`;
}

function renderLibrarianLoginForm(csrf, identifier = '', hasAdmin = true) {
  return `<div class="auth-wrap"><div class="auth-card" style="border-top:3px solid var(--forest);">
    <span class="eyebrow">Administrator Access</span><h1>Librarian Login</h1>
    <p class="auth-sub">Sign in with your administrator email or username to manage CSE textbooks, borrowing approvals, extensions, lost book reports, and returns.</p>
    <form method="post" action="/librarian/login" class="form-stack">
      <input type="hidden" name="csrf_token" value="${esc(csrf)}">
      <div class="field"><label for="libIdentifier">Email or Username</label><input id="libIdentifier" type="text" name="identifier" class="input" required autocomplete="username" value="${esc(identifier)}" placeholder="librarian@example.edu or username"></div>
      <div class="field"><label for="libPassword">Password</label><input id="libPassword" type="password" name="password" class="input" required autocomplete="current-password" placeholder="Enter your password"></div>
      <button type="submit" class="btn btn-primary btn-lg" style="width:100%;">Sign In to Librarian Console</button>
    </form>
    <div class="auth-footer">${!hasAdmin ? 'First-time administrator? <a href="/admin/setup"><strong>Complete Librarian Setup</strong></a><br>' : ''}<span style="display:inline-block;margin-top:8px;font-size:0.84rem;">Student looking for textbooks? <a href="/student/login">Go to Student Login</a></span></div>
  </div></div>`;
}

app.get(['/student/register', '/register'], (req, res) => {
  if (req.bb.user) return res.redirect(req.bb.user.role === 'admin' ? '/librarian' : '/dashboard');
  res.send(renderLayout({ title: 'Student Registration — BookBridge CSE', activePath: '/student/register', user: null, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderStudentRegisterForm(req.bb.sess.csrf_token) }));
});

app.post(['/student/register', '/register'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res)) return;
    const result = await runBridge('register', req.body || {});
    if (result.ok) {
      flash(req.bb.sess, result.message, 'success');
      return res.redirect(`/student/login${result.email ? `?email=${encodeURIComponent(result.email)}` : ''}`);
    }
    if (result.access_restricted) {
      return res.status(403).send(renderLayout({
        title: 'Access Restricted — BookBridge CSE',
        activePath: '/student/register',
        user: null,
        hasAdmin: req.bb.hasAdmin,
        csrf: req.bb.sess.csrf_token,
        flashes: popFlashes(req.bb.sess),
        bodyHtml: renderStudentRegisterForm(req.bb.sess.csrf_token, req.body || {}),
        accessPopup: { title: result.title || 'ACCESS RESTRICTED!', message: result.message },
      }));
    }
    flash(req.bb.sess, result.message || 'Registration failed.', 'error');
    return res.status(400).send(renderLayout({ title: 'Student Registration — BookBridge CSE', activePath: '/student/register', user: null, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderStudentRegisterForm(req.bb.sess.csrf_token, req.body || {}) }));
  } catch (err) { next(err); }
});

app.get(['/student/login', '/login'], (req, res) => {
  if (req.bb.user) return res.redirect(req.bb.user.role === 'admin' ? '/librarian' : '/dashboard');
  const prefillEmail = String(req.query.email || '').trim().toLowerCase();
  res.send(renderLayout({
    title: 'Student Login — BookBridge CSE',
    activePath: '/student/login',
    user: null,
    hasAdmin: req.bb.hasAdmin,
    csrf: req.bb.sess.csrf_token,
    flashes: popFlashes(req.bb.sess),
    bodyHtml: renderStudentLoginForm(req.bb.sess.csrf_token, prefillEmail),
  }));
});

app.post(['/student/login', '/login'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res)) return;
    const result = await runBridge('login', req.body || {});
    if (result.ok) {
      // Strictly student role only; ignore any librarian ?next= path
      const nextSess = rotateSession(res, req, result.user.user_id);
      flash(nextSess, result.message, 'success');
      const rawNext = safeNext(req.query.next, '/dashboard');
      const target = (rawNext.startsWith('/librarian') || rawNext.startsWith('/admin')) ? '/dashboard' : rawNext;
      return res.redirect(target);
    }
    if (result.access_restricted) {
      return res.status(403).send(renderLayout({
        title: 'Access Restricted — BookBridge CSE',
        activePath: '/student/login',
        user: null,
        hasAdmin: req.bb.hasAdmin,
        csrf: req.bb.sess.csrf_token,
        flashes: popFlashes(req.bb.sess),
        bodyHtml: renderStudentLoginForm(req.bb.sess.csrf_token, req.body?.email || ''),
        accessPopup: { title: result.title || 'ACCESS RESTRICTED!', message: result.message },
      }));
    }
    flash(req.bb.sess, result.message || 'Invalid credentials.', 'error');
    return res.status(401).send(renderLayout({
      title: 'Student Login — BookBridge CSE',
      activePath: '/student/login',
      user: null,
      hasAdmin: req.bb.hasAdmin,
      csrf: req.bb.sess.csrf_token,
      flashes: popFlashes(req.bb.sess),
      bodyHtml: renderStudentLoginForm(req.bb.sess.csrf_token, req.body?.email || ''),
    }));
  } catch (err) { next(err); }
});

app.get(['/librarian/login', '/admin/login'], (req, res) => {
  if (req.bb.user) {
    if (req.bb.user.role === 'admin') return res.redirect('/librarian');
    flash(req.bb.sess, 'You are signed in as a student. Log out first to access Librarian Login.', 'warning');
    return res.redirect('/dashboard');
  }
  res.send(renderLayout({ title: 'Librarian Login — BookBridge CSE', activePath: '/librarian/login', user: null, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderLibrarianLoginForm(req.bb.sess.csrf_token, '', req.bb.hasAdmin) }));
});

app.post(['/librarian/login', '/admin/login'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res)) return;
    const result = await runBridge('librarian_login', req.body || {});
    if (result.ok) {
      const nextSess = rotateSession(res, req, result.user.user_id);
      flash(nextSess, result.message, 'success');
      const rawNext = safeNext(req.query.next, '/librarian');
      const target = (rawNext.startsWith('/librarian') || rawNext.startsWith('/admin')) ? rawNext : '/librarian';
      return res.redirect(target);
    }
    flash(req.bb.sess, result.message || 'Invalid librarian credentials.', 'error');
    return res.status(401).send(renderLayout({ title: 'Librarian Login — BookBridge CSE', activePath: '/librarian/login', user: null, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderLibrarianLoginForm(req.bb.sess.csrf_token, req.body?.identifier || '', req.bb.hasAdmin) }));
  } catch (err) { next(err); }
});

app.post(['/logout', '/student/logout', '/librarian/logout', '/admin/logout'], (req, res) => {
  if (!checkCsrfOrAbort(req, res)) return;
  const old = parseCookies(req)[SESSION_COOKIE];
  if (old) sessions.delete(old);
  clearSessionCookie(res, req);
  const nextSess = rotateSession(res, req, null);
  flash(nextSess, 'You have been signed out.', 'success');
  return res.redirect('/');
});

// ---------------------------------------------------------------------------
// Student Dashboard Routes
// ---------------------------------------------------------------------------
function renderNotificationsPanel(notifications, unreadCount, csrf) {
  const items = (notifications || [])
    .map((n) => `<div class="notif-item${Number(n.is_read) ? '' : ' notif-unread'}">
      <div class="notif-body">
        <div class="notif-title">${esc(n.title)}</div>
        <div class="notif-msg">${esc(n.message)}</div>
        <div class="notif-meta">${esc(n.created_at || '')}</div>
      </div>
      ${Number(n.is_read) ? '' : `<form method="post" action="/notifications/${esc(n.notification_id)}/read" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-secondary btn-sm">Mark Read</button></form>`}
    </div>`)
    .join('');
  return `<div class="panel">
    <div class="panel-head"><h2>Return Reminders &amp; Notifications${unreadCount ? ` <span class="notif-count-badge">${esc(unreadCount)} unread</span>` : ''}</h2></div>
    ${items ? `<div class="notif-list">${items}</div>` : '<p style="color:var(--ink-soft);margin:0;">No return reminders or notifications right now.</p>'}
  </div>`;
}

async function renderDashboard(req, res, tab, activePath) {
  if (!requireStudent(req, res)) return;
  const data = await runBridge('dashboard', { user_id: req.bb.user.user_id });
  if (data.status === 403) return renderErrorPage(res, req.bb, 403, 'ACCESS RESTRICTED!', data.message);
  const csrf = req.bb.sess.csrf_token;
  let contentHtml = '';
  const extDayOpts = (data.extension_day_options || EXTENSION_DAY_OPTIONS)
    .map((d) => `<option value="${d}">${d} days</option>`)
    .join('');

  if (tab === 'overview') {
    const activeRows = data.active_borrowings
      .map((b) => {
        const durLabel = b.approved_duration_days ? `${b.approved_duration_days}d approved` : `${b.requested_duration_days || 14}d requested`;
        const ovBadge = b.is_overdue ? `<span class="overdue-badge">${esc(b.days_overdue)}d overdue</span>` : '';
        return `<tr><td><a href="/books/${esc(b.book_id)}"><strong>${esc(b.title)}</strong></a><br><small style="color:var(--ink-faint);">${esc(b.author)}</small></td><td class="tabular">${esc(durLabel)}</td><td class="tabular">${esc(b.borrow_date || '—')}</td><td class="tabular">${esc(b.due_date || '—')} ${ovBadge}</td><td><span class="status-text status-${esc(statusSlug(b.status))}">${esc(b.status)}</span></td></tr>`;
      })
      .join('');
    contentHtml = `
      <div class="kpi-grid">
        <div class="kpi-card"><span class="kpi-label">Issued Textbooks</span><span class="kpi-value">${data.issued_borrowings.length}</span></div>
        <div class="kpi-card"><span class="kpi-label">Pending Requests</span><span class="kpi-value">${data.pending_borrowings.length}</span></div>
        <div class="kpi-card"><span class="kpi-label">Unread Reminders</span><span class="kpi-value">${data.unread_notifications || 0}</span></div>
        <div class="kpi-card"><span class="kpi-label">Extension Requests</span><span class="kpi-value">${(data.extension_requests || []).length}</span></div>
      </div>
      ${renderNotificationsPanel(data.notifications, data.unread_notifications, csrf)}
      <div class="panel"><div class="panel-head"><h2>Currently Issued &amp; Pending Library Books</h2><a href="/my-books" class="btn btn-secondary btn-sm">Open My Books</a></div>
        ${activeRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Book</th><th>Duration</th><th>Issued</th><th>Due Date</th><th>Status</th></tr></thead><tbody>${activeRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No active borrowed books or pending requests. <a href="/borrow">Borrow a CSE textbook</a> to submit a request.</p>'}
      </div>
      <div class="panel"><div class="panel-head"><h2>Exchange Summary</h2><a href="/my-exchange" class="btn btn-secondary btn-sm">Manage Exchanges</a></div>
        <p style="color:var(--ink-soft);margin:0;">You have <strong class="tabular">${data.incoming.length}</strong> incoming and <strong class="tabular">${data.outgoing.length}</strong> outgoing exchange requests across <strong class="tabular">${data.listings.length}</strong> personal textbook listings.</p>
      </div>`;
  } else if (tab === 'library') {
    const activeRows = data.active_borrowings
      .map((b) => {
        const isIssued = b.status === 'Issued' || b.status === 'Borrowed';
        const durText = b.approved_duration_days
          ? `${b.approved_duration_days}d approved`
          : `${b.requested_duration_days || 14}d requested`;
        const ovBadge = b.is_overdue ? `<br><span class="overdue-badge">${esc(b.days_overdue)}d overdue</span>` : '';
        let actionControls = '<span style="font-size:0.8rem;color:var(--ink-faint);">Awaiting issue</span>';
        if (isIssued) {
          const extControl = b.has_pending_extension
            ? `<div style="font-size:0.8rem;color:var(--warning);font-weight:600;margin-bottom:6px;">Extension Pending</div>`
            : `<details class="inline-expand"><summary class="btn btn-secondary btn-sm">Request Return Extension</summary>
                <form method="post" action="/borrowings/${esc(b.borrowing_id)}/extend" class="form-stack expand-form" data-ext-form>
                  <input type="hidden" name="csrf_token" value="${esc(csrf)}">
                  <div class="field"><label>Additional Days</label><select name="additional_days" class="select ext-days-select" data-current-due="${esc(b.due_date || data.today_iso)}" data-preview-target="extPreview-${esc(b.borrowing_id)}">${extDayOpts}</select></div>
                  <div class="ext-preview-line">New requested return date: <strong id="extPreview-${esc(b.borrowing_id)}" class="tabular">—</strong></div>
                  <div class="field"><label>Reason *</label><textarea name="reason" class="textarea" required minlength="5" maxlength="500" placeholder="Briefly explain why you need more time"></textarea></div>
                  <button type="submit" class="btn btn-primary btn-sm">Submit Extension Request</button>
                </form>
              </details>`;
          const lostControl = `<details class="inline-expand"><summary class="btn btn-danger btn-sm">Report Lost Book</summary>
              <form method="post" action="/borrowings/${esc(b.borrowing_id)}/report-lost" class="form-stack expand-form">
                <input type="hidden" name="csrf_token" value="${esc(csrf)}">
                <div class="field"><label>What happened? *</label><textarea name="description" class="textarea" required minlength="8" maxlength="1200" placeholder="Describe when and where the book was lost"></textarea></div>
                <button type="submit" class="btn btn-danger btn-sm">Submit Lost Book Report</button>
              </form>
            </details>`;
          actionControls = `<div class="stacked-actions">${extControl}${lostControl}</div>`;
        }
        return `<tr${b.is_overdue ? ' class="row-overdue"' : ''}><td class="tabular">#${esc(b.borrowing_id)}</td><td><a href="/books/${esc(b.book_id)}"><strong>${esc(b.title)}</strong></a><br><small style="color:var(--ink-faint);">${esc(b.author)} &middot; ${esc(b.category)}</small></td><td class="tabular">${esc(durText)}</td><td class="tabular">${esc(b.borrow_date || '—')}</td><td class="tabular">${esc(b.due_date || '—')}${ovBadge}</td><td><span class="status-text status-${esc(statusSlug(b.status))}">${esc(b.status)}</span></td><td>${actionControls}</td></tr>`;
      })
      .join('');
    const extRows = (data.extension_requests || [])
      .map((e) => `<tr><td><strong>${esc(e.book_title)}</strong></td><td class="tabular">${esc(e.original_due_date)}</td><td class="tabular">+${esc(e.requested_days)} days &rarr; ${esc(e.requested_due_date)}</td><td style="max-width:220px;">${esc(e.reason)}</td><td><span class="status-text status-${esc(statusSlug(e.status))}">${esc(e.status)}</span></td><td>${esc(e.librarian_notes || '—')}</td></tr>`)
      .join('');
    const lostRows = (data.lost_reports || [])
      .map((lr) => `<tr><td><strong>${esc(lr.book_title)}</strong><br><small style="color:var(--ink-faint);">${esc(lr.book_author)}</small></td><td style="max-width:240px;">${esc(lr.description)}</td><td><span class="status-text status-${esc(statusSlug(lr.status))}">${esc(lr.status)}</span></td><td style="max-width:240px;">${esc(lr.librarian_response || 'Awaiting librarian review')}</td><td class="tabular">${esc(lr.updated_at || lr.created_at)}</td></tr>`)
      .join('');
    const histRows = data.reading_history
      .map((b) => `<tr><td><a href="/books/${esc(b.book_id)}"><strong>${esc(b.title)}</strong></a><br><small style="color:var(--ink-faint);">${esc(b.author)}</small></td><td class="tabular">${esc(b.borrow_date || b.request_date)}</td><td class="tabular">${esc(b.return_date || '—')}</td><td><span class="status-text status-returned">${esc(b.status)}</span></td></tr>`)
      .join('');
    contentHtml = `
      ${renderCollectionBox(true)}
      <div style="margin-top:20px;">${renderNotificationsPanel(data.notifications, data.unread_notifications, csrf)}</div>
      <div class="panel"><div class="panel-head"><h2>Currently Borrowed &amp; Pending Requests</h2><a href="/borrow" class="btn btn-primary btn-sm">Borrow Another Book</a></div>
        ${activeRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Textbook</th><th>Duration</th><th>Issued</th><th>Due Date</th><th>Status</th><th>Options</th></tr></thead><tbody>${activeRows}</tbody></table></div><p style="font-size:0.84rem;color:var(--ink-faint);margin:14px 0 0;">Returns are verified and marked complete by the librarian when the physical textbook is handed back.</p>` : '<p style="color:var(--ink-soft);margin:0;">No active issued books or pending requests right now.</p>'}
      </div>
      <div class="panel"><div class="panel-head"><h2>My Extension Requests</h2></div>
        ${extRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Book</th><th>Original Due</th><th>Requested Extension</th><th>Reason</th><th>Status</th><th>Librarian Note</th></tr></thead><tbody>${extRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No return extension requests submitted yet.</p>'}
      </div>
      <div class="panel"><div class="panel-head"><h2>My Lost Book Reports</h2></div>
        ${lostRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Book</th><th>Your Explanation</th><th>Status</th><th>Librarian Response</th><th>Updated</th></tr></thead><tbody>${lostRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No lost book reports submitted.</p>'}
      </div>
      <div class="panel"><div class="panel-head"><h2>Returned Books History</h2></div>
        ${histRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Textbook</th><th>Issued</th><th>Returned</th><th>Status</th></tr></thead><tbody>${histRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">Returned textbooks will appear here once processed by the librarian.</p>'}
      </div>`;
  } else if (tab === 'exchange') {
    const listRows = data.listings
      .map((l) => `<tr><td><a href="/exchange/${esc(l.listing_id)}"><strong>${esc(l.title)}</strong></a><br><small style="color:var(--ink-faint);">${esc(l.author)}</small></td><td>${esc(l.category)}</td><td>${esc(l.condition)}</td><td>${esc(l.preferred_exchange || 'Open to offers')}</td><td><span class="status-text status-${esc(statusSlug(l.status))}">${esc(l.status)}</span></td></tr>`)
      .join('');
    const inRows = data.incoming
      .map((r) => {
        let actHtml = '<span style="font-size:0.8rem;color:var(--ink-faint);">—</span>';
        if (r.status === 'Pending') {
          actHtml = `<form method="post" action="/exchange/requests/${esc(r.request_id)}/respond" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="action" value="accept"><button type="submit" class="btn btn-primary btn-sm">Accept</button></form>
                     <form method="post" action="/exchange/requests/${esc(r.request_id)}/respond" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="action" value="reject"><button type="submit" class="btn btn-secondary btn-sm">Reject</button></form>`;
        } else if (r.status === 'Accepted' && !r.owner_confirmed) {
          actHtml = `<form method="post" action="/exchange/requests/${esc(r.request_id)}/confirm" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-gold btn-sm">Confirm Completed</button></form>`;
        } else if (r.status === 'Accepted') {
          actHtml = '<span style="font-size:0.8rem;color:var(--ink-faint);">Waiting for student</span>';
        }
        return `<tr><td><strong>${esc(r.listing_title)}</strong></td><td>${esc(r.requester_name)}<br><small style="color:var(--ink-faint);">${esc(r.request_date)}</small></td><td>${esc(r.offered_title || 'Not specified')}</td><td style="max-width:220px;">${esc(r.message || '—')}</td><td><span class="status-text status-${esc(statusSlug(r.status))}">${esc(r.status)}</span>${r.status === 'Accepted' ? `<br><small style="color:var(--ink-faint);">Owner: ${r.owner_confirmed ? 'Yes' : 'Pending'} &middot; Student: ${r.requester_confirmed ? 'Yes' : 'Pending'}</small>` : ''}</td><td><div class="table-actions">${actHtml}</div></td></tr>`;
      })
      .join('');
    const outRows = data.outgoing
      .map((r) => {
        let actHtml = '<span style="font-size:0.8rem;color:var(--ink-faint);">—</span>';
        if (r.status === 'Accepted' && !r.requester_confirmed) {
          actHtml = `<form method="post" action="/exchange/requests/${esc(r.request_id)}/confirm" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-gold btn-sm">Confirm Completed</button></form>`;
        } else if (r.status === 'Accepted') {
          actHtml = '<span style="font-size:0.8rem;color:var(--ink-faint);">Waiting for owner</span>';
        }
        return `<tr><td><strong>${esc(r.listing_title)}</strong></td><td>${esc(r.owner_name)}</td><td>${esc(r.offered_title || 'Not specified')}</td><td class="tabular">${esc(r.request_date)}</td><td><span class="status-text status-${esc(statusSlug(r.status))}">${esc(r.status)}</span>${r.status === 'Accepted' ? `<br><small style="color:var(--ink-faint);">Owner: ${r.owner_confirmed ? 'Yes' : 'Pending'} &middot; You: ${r.requester_confirmed ? 'Yes' : 'Pending'}</small>` : ''}</td><td>${actHtml}</td></tr>`;
      })
      .join('');
    contentHtml = `
      <div class="panel"><div class="panel-head"><h2>My Exchange Listings</h2><a href="/exchange/list" class="btn btn-primary btn-sm">List Your Textbook</a></div>${listRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Textbook</th><th>Category</th><th>Condition</th><th>Preferred Exchange</th><th>Status</th></tr></thead><tbody>${listRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">You have not listed any personal CSE textbooks for exchange yet.</p>'}</div>
      <div class="panel"><div class="panel-head"><h2>Incoming Exchange Requests</h2></div>${inRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Listed Book</th><th>Student</th><th>Offered Book</th><th>Message</th><th>Status</th><th>Action</th></tr></thead><tbody>${inRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No incoming exchange requests yet.</p>'}</div>
      <div class="panel"><div class="panel-head"><h2>Outgoing Exchange Requests</h2></div>${outRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Requested Book</th><th>Owner</th><th>Your Offered Book</th><th>Date</th><th>Status</th><th>Action</th></tr></thead><tbody>${outRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">You have not sent any exchange requests yet.</p>'}</div>`;
  } else {
    contentHtml = `<div class="panel" style="max-width:600px;"><div class="panel-head"><h2>Student Profile</h2></div>
      <form method="post" action="/profile" class="form-stack">
        <input type="hidden" name="csrf_token" value="${esc(csrf)}">
        <div class="field"><label for="profName">Full Name</label><input id="profName" type="text" name="full_name" class="input" required minlength="2" maxlength="120" value="${esc(req.bb.user.full_name)}"></div>
        <div class="field"><label for="profEmail">Official College Email</label><input id="profEmail" type="email" class="input" value="${esc(req.bb.user.email)}" disabled><span class="field-hint">Official @cambridge.edu.in address linked to your library history.</span></div>
        <div class="field"><label for="profPhone">Phone Number</label><input id="profPhone" type="tel" name="phone" class="input" maxlength="20" value="${esc(req.bb.user.phone || '')}" placeholder="+91 98765 43210"></div>
        <div><button type="submit" class="btn btn-primary">Save Changes</button></div>
      </form></div>`;
  }

  const bodyHtml = `<section class="page-banner"><div class="container"><div class="banner-row">
      <div><span class="eyebrow">Student Dashboard</span><h1>Welcome back, ${esc(req.bb.user.full_name)}!</h1><p>Track issued textbooks, return reminders, extension requests, lost book reports, and peer exchange offers.</p></div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;"><a href="/borrow" class="btn btn-secondary">Borrow Book</a><a href="/exchange/list" class="btn btn-primary">List Textbook</a></div>
    </div></div></section>
    <section class="section" style="padding-top:28px;"><div class="container">
      <nav class="tabs-bar" aria-label="Student dashboard sections">
        <a href="/dashboard" class="tab-link${tab === 'overview' ? ' active' : ''}">Overview</a>
        <a href="/my-books" class="tab-link${tab === 'library' ? ' active' : ''}">My Books</a>
        <a href="/my-exchange" class="tab-link${tab === 'exchange' ? ' active' : ''}">My Exchange</a>
        <a href="/profile" class="tab-link${tab === 'profile' ? ' active' : ''}">Profile</a>
      </nav>${contentHtml}
    </div></section>`;
  res.send(renderLayout({ title: 'Student Dashboard — BookBridge CSE', activePath, user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf, flashes: popFlashes(req.bb.sess), bodyHtml }));
}

app.get(['/dashboard', '/student/dashboard'], (req, res, next) => renderDashboard(req, res, 'overview', '/dashboard').catch(next));
app.get(['/my-books', '/my-library'], (req, res, next) => renderDashboard(req, res, 'library', '/my-books').catch(next));
app.get('/my-exchange', (req, res, next) => renderDashboard(req, res, 'exchange', '/my-exchange').catch(next));
app.get('/profile', (req, res, next) => renderDashboard(req, res, 'profile', '/profile').catch(next));

app.post('/borrowings/:borrowingId/extend', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('request_extension', {
      borrowing_id: Number(req.params.borrowingId),
      user_id: req.bb.user.user_id,
      additional_days: req.body.additional_days || '',
      reason: req.body.reason || '',
    });
    if (result.status === 403) return renderErrorPage(res, req.bb, 403, 'Access Restricted', result.message);
    flash(req.bb.sess, result.message || 'Could not submit extension request.', result.ok ? 'success' : 'error');
    return res.redirect('/my-books');
  } catch (err) { next(err); }
});

app.post('/borrowings/:borrowingId/report-lost', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('report_lost_book', {
      borrowing_id: Number(req.params.borrowingId),
      user_id: req.bb.user.user_id,
      description: req.body.description || req.body.explanation || '',
    });
    if (result.status === 403) return renderErrorPage(res, req.bb, 403, 'Access Restricted', result.message);
    flash(req.bb.sess, result.message || 'Could not submit lost book report.', result.ok ? 'success' : 'error');
    return res.redirect('/my-books');
  } catch (err) { next(err); }
});

app.post('/notifications/:notificationId/read', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    await runBridge('mark_notification_read', {
      notification_id: Number(req.params.notificationId),
      user_id: req.bb.user.user_id,
    });
    const back = safeNext(req.get('referer') ? new URL(req.get('referer')).pathname : '/my-books', '/my-books');
    return res.redirect(back);
  } catch (err) { next(err); }
});

app.post('/profile', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireStudent(req, res)) return;
    const result = await runBridge('update_profile', { user_id: req.bb.user.user_id, full_name: req.body.full_name || '', phone: req.body.phone || '' });
    flash(req.bb.sess, result.message || 'Could not update profile.', result.ok ? 'success' : 'error');
    return res.redirect('/profile');
  } catch (err) { next(err); }
});

// ---------------------------------------------------------------------------
// About & Contact
// ---------------------------------------------------------------------------
app.get('/about', async (req, res, next) => {
  try {
    const data = await runBridge('about');
    const s = data.stats;
    const bodyHtml = `
      <section class="page-banner"><div class="container"><span class="eyebrow">About BookBridge CSE</span><h1>Built Exclusively for Computer Science &amp; Engineering Students</h1><p>BookBridge unites a curated CSE digital library catalogue with a peer-to-peer technical textbook exchange — helping students learn, borrow, and share resources efficiently.</p></div></section>
      <section class="section"><div class="container"><div class="split-feature">
        <div><span class="eyebrow">Vision &amp; Mission</span><h2 class="section-title">Every Core Textbook Within Reach</h2><p style="font-size:1.02rem;color:var(--ink-soft);">Engineering textbooks across programming, algorithms, operating systems, databases, networks, cybersecurity, and AI are expensive and essential every semester. BookBridge helps CSE students discover standard references quickly, request 14-day library loans, and swap used books with classmates instead of letting them sit idle.</p><p style="font-size:0.98rem;color:var(--ink-soft);margin-bottom:0;">Our mission is to pair a structured librarian-controlled inventory with a responsible peer textbook exchange powered by Python, Flask, and SQLite.</p></div>
        <div class="split-media"><img src="/static/images/community_exchange_readers.jpg" alt="Students sharing technical textbooks"></div>
      </div></div></section>
      <section class="section section-cream"><div class="container">
        <div class="section-head"><div><span class="eyebrow">Why It Matters</span><h2 class="section-title">Benefits for CSE Students</h2></div></div>
        <div class="values-grid">
          <div class="value-card"><h3>Focused Catalogue</h3><p>Zero clutter — every title belongs to one of 13 Computer Science and Engineering disciplines.</p></div>
          <div class="value-card"><h3>Live Availability</h3><p>Real SQLite copy counts show whether a textbook is Available, Partially Available, Borrowed, or Unavailable.</p></div>
          <div class="value-card"><h3>Lower Book Costs</h3><p>Exchanging completed semester textbooks with peers saves money and reduces wasted print copies.</p></div>
          <div class="value-card"><h3>Organized Loans</h3><p>Librarian-verified issuing and return tracking keep 14-day due dates clear for everyone.</p></div>
          <div class="value-card"><h3>Peer Community</h3><p>Dual confirmation on book swaps builds trust and keeps technical references circulating across batches.</p></div>
        </div>
      </div></section>
      <section class="section" id="institutional"><div class="container"><div class="institutional-box">
        <span class="eyebrow">Transparency &amp; Roadmap</span><h2 class="section-title">Future Integration With Physical College Libraries</h2>
        <p style="font-size:1.02rem;color:var(--ink-soft);max-width:780px;">BookBridge is <strong>not officially connected</strong> to any existing college or university library database. Today it operates independently with a curated CSE textbook catalogue and student-submitted exchange records.</p>
        <p style="font-size:0.96rem;color:var(--ink-soft);max-width:780px;margin-bottom:24px;">Its relational SQLite schema (Users, Books, Borrowings, Exchange Listings, and Exchange Requests) and role-separated librarian console are designed so a physical college library can integrate its official inventory, student IDs, and circulation desk in the future with institutional approval.</p>
        <div class="stats-grid" style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-md);overflow:hidden;">
          <div class="stat-cell"><span class="stat-num">${esc(s.total_books)}</span><span class="stat-label">CSE Textbooks</span></div>
          <div class="stat-cell"><span class="stat-num">${esc(s.registered_students)}</span><span class="stat-label">Registered Students</span></div>
          <div class="stat-cell"><span class="stat-num">${esc(s.successful_exchanges)}</span><span class="stat-label">Completed Exchanges</span></div>
          <div class="stat-cell"><span class="stat-num">${esc(s.categories)}</span><span class="stat-label">CSE Categories</span></div>
        </div>
      </div></div></section>`;
    res.send(renderLayout({ title: 'About Us — BookBridge CSE', activePath: '/about', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

function renderContactForm(csrf, user, form = {}) {
  return `<section class="page-banner"><div class="container"><span class="eyebrow">Get in Touch</span><h1>Contact BookBridge</h1><p>Questions about borrowing, suggestions for new CSE textbooks, or future library integration? Send us a note.</p></div></section>
  <section class="section" style="padding-top:42px;"><div class="container"><div class="contact-grid">
    <div class="panel"><div class="panel-head"><h2>Send a Message</h2></div>
      <form method="post" action="/contact" class="form-stack"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
        <div class="form-row-2">
          <div class="field"><label for="cName">Your Name *</label><input id="cName" type="text" name="name" class="input" required minlength="2" maxlength="120" value="${esc(form.name ?? user?.full_name ?? '')}"></div>
          <div class="field"><label for="cEmail">Email Address *</label><input id="cEmail" type="email" name="email" class="input" required maxlength="160" value="${esc(form.email ?? user?.email ?? '')}"></div>
        </div>
        <div class="field"><label for="cSubject">Subject *</label><input id="cSubject" type="text" name="subject" class="input" required maxlength="160" value="${esc(form.subject || '')}" placeholder="Textbook suggestion, exchange help, or feedback"></div>
        <div class="field"><label for="cMessage">Message *</label><textarea id="cMessage" name="message" class="textarea" required minlength="5" maxlength="2000" placeholder="Tell us how we can help...">${esc(form.message || '')}</textarea></div>
        <div><button type="submit" class="btn btn-primary btn-lg">Send Message</button></div>
      </form>
    </div>
    <div class="panel" style="background:var(--cream);"><span class="eyebrow">Community Desk</span><h2 style="font-size:1.5rem;">How We Can Help</h2>
      <div class="contact-info-list">
        <div class="contact-info-item"><h4>CSE Textbook Suggestions</h4><p>Recommend missing editions across algorithms, systems, cybersecurity, cloud, or AI.</p></div>
        <div class="contact-info-item"><h4>Exchange Support</h4><p>Report inaccurate peer listings or ask questions about the swap confirmation process.</p></div>
        <div class="contact-info-item"><h4>Institutional Inquiries</h4><p>Faculty and library coordinators interested in future integration are welcome to reach out anytime.</p></div>
      </div>
    </div>
  </div></div></section>`;
}

app.get('/contact', (req, res) => {
  res.send(renderLayout({ title: 'Contact Us — BookBridge CSE', activePath: '/contact', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderContactForm(req.bb.sess.csrf_token, req.bb.user) }));
});

app.post('/contact', async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res)) return;
    const result = await runBridge('contact', req.body || {});
    if (result.ok) { flash(req.bb.sess, result.message, 'success'); return res.redirect('/contact'); }
    flash(req.bb.sess, result.message || 'Please complete all fields.', 'error');
    return res.status(400).send(renderLayout({ title: 'Contact Us — BookBridge CSE', activePath: '/contact', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderContactForm(req.bb.sess.csrf_token, req.bb.user, req.body || {}) }));
  } catch (err) { next(err); }
});

// ---------------------------------------------------------------------------
// Librarian Setup & 11-Item Sidebar Dashboard
// ---------------------------------------------------------------------------
function renderAdminSetupForm(csrf, form = {}) {
  return `<div class="auth-wrap" style="max-width:560px;"><div class="auth-card">
    <span class="eyebrow">First-Time Setup</span><h1>Create Librarian Account</h1>
    <p class="auth-sub">Set up the primary BookBridge CSE librarian account. This page locks automatically as soon as an administrator exists.</p>
    <form method="post" class="form-stack"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
      <div class="field"><label for="adminName">Full Name *</label><input id="adminName" type="text" name="full_name" class="input" required minlength="2" maxlength="120" value="${esc(form.full_name || '')}"></div>
      <div class="form-row-2">
        <div class="field"><label for="adminEmail">Email Address *</label><input id="adminEmail" type="email" name="email" class="input" required maxlength="160" value="${esc(form.email || '')}"></div>
        <div class="field"><label for="adminUser">Username (optional)</label><input id="adminUser" type="text" name="username" class="input" maxlength="40" value="${esc(form.username || '')}" placeholder="e.g., librarian"></div>
      </div>
      <div class="field"><label for="adminPhone">Phone Number (optional)</label><input id="adminPhone" type="tel" name="phone" class="input" maxlength="20" value="${esc(form.phone || '')}"></div>
      <div class="form-row-2">
        <div class="field"><label for="adminPw">Password *</label><input id="adminPw" type="password" name="password" class="input" required minlength="8" autocomplete="new-password" placeholder="8+ characters"></div>
        <div class="field"><label for="adminPw2">Confirm Password *</label><input id="adminPw2" type="password" name="confirm_password" class="input" required minlength="8" autocomplete="new-password"></div>
      </div>
      <button type="submit" class="btn btn-primary btn-lg" style="width:100%;">Complete Librarian Setup</button>
    </form>
  </div></div>`;
}

app.get(['/admin/setup', '/librarian/setup'], (req, res) => {
  if (req.bb.hasAdmin) {
    return res.status(403).send(renderLayout({
      title: 'Librarian Setup Locked — BookBridge CSE',
      activePath: '/admin/setup',
      user: req.bb.user,
      hasAdmin: true,
      csrf: req.bb.sess.csrf_token,
      flashes: popFlashes(req.bb.sess),
      bodyHtml: `<div class="auth-wrap" style="max-width:560px;"><div class="auth-card" style="text-align:center;">
        <span class="eyebrow">Single Librarian Policy</span>
        <h1>Librarian Account Already Exists</h1>
        <p class="auth-sub">${esc(SINGLE_LIBRARIAN_MESSAGE)}</p>
        <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:20px;">
          <a href="/librarian/login" class="btn btn-primary">Go to Librarian Login</a>
          <a href="/" class="btn btn-secondary">Return Home</a>
        </div>
      </div></div>`,
    }));
  }
  res.send(renderLayout({ title: 'Librarian Setup — BookBridge CSE', activePath: '/admin/setup', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderAdminSetupForm(req.bb.sess.csrf_token) }));
});

app.post(['/admin/setup', '/librarian/setup'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res)) return;
    const result = await runBridge('admin_setup', req.body || {});
    if (result.ok) {
      const nextSess = rotateSession(res, req, result.user.user_id);
      flash(nextSess, result.message, 'success');
      return res.redirect('/librarian');
    }
    if (result.locked) {
      return res.status(403).send(renderLayout({
        title: 'Librarian Setup Locked — BookBridge CSE',
        activePath: '/admin/setup',
        user: req.bb.user,
        hasAdmin: true,
        csrf: req.bb.sess.csrf_token,
        flashes: popFlashes(req.bb.sess),
        bodyHtml: `<div class="auth-wrap" style="max-width:560px;"><div class="auth-card" style="text-align:center;">
          <span class="eyebrow">Single Librarian Policy</span>
          <h1>Librarian Account Already Exists</h1>
          <p class="auth-sub">${esc(result.message || SINGLE_LIBRARIAN_MESSAGE)}</p>
          <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:20px;">
            <a href="/librarian/login" class="btn btn-primary">Go to Librarian Login</a>
            <a href="/" class="btn btn-secondary">Return Home</a>
          </div>
        </div></div>`,
      }));
    }
    flash(req.bb.sess, result.message || 'Setup failed.', 'error');
    return res.status(400).send(renderLayout({ title: 'Librarian Setup — BookBridge CSE', activePath: '/admin/setup', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf: req.bb.sess.csrf_token, flashes: popFlashes(req.bb.sess), bodyHtml: renderAdminSetupForm(req.bb.sess.csrf_token, req.body || {}) }));
  } catch (err) { next(err); }
});

app.get(['/librarian', '/admin'], async (req, res, next) => {
  try {
    if (!requireAdmin(req, res)) return;
    const valid = new Set(['overview', 'books', 'add-book', 'availability', 'borrow-requests', 'extensions', 'issued', 'returns', 'lost-reports', 'exchanges', 'students', 'reports']);
    const section = valid.has(String(req.query.section || 'overview')) ? String(req.query.section || 'overview') : 'overview';
    const q = String(req.query.q || '').trim();
    const data = await runBridge('admin_data', { section, q, edit_book: req.query.edit_book || '' });
    const csrf = req.bb.sess.csrf_token;
    const s = data.stats;
    const sl = (k) => `sidebar-link${section === k ? ' active' : ''}`;
    let mainHtml = '';

    if (section === 'overview') {
      const ovRows = (data.overdue_books || [])
        .map((br) => `<tr class="row-overdue"><td class="tabular">#${esc(br.borrowing_id)}</td><td><strong>${esc(br.student_name)}</strong><br><small style="color:var(--ink-faint);">${esc(br.student_email)}</small></td><td><strong>${esc(br.title)}</strong></td><td class="tabular">${esc(br.due_date || '—')}</td><td><span class="overdue-badge">${esc(br.days_overdue)}d overdue</span></td><td><form method="post" action="/librarian/borrowings/${esc(br.borrowing_id)}/status" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="return_section" value="overview"><input type="hidden" name="action" value="return"><button type="submit" class="btn btn-gold btn-sm">Mark Returned</button></form></td></tr>`)
        .join('');
      mainHtml = `
        <div class="admin-header"><div><span class="eyebrow">Library Circulation Center</span><h1>Dashboard Overview</h1></div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;"><a href="/librarian?section=add-book" class="btn btn-primary btn-sm">Add New Book</a><a href="/librarian?section=borrow-requests" class="btn btn-secondary btn-sm">Review Borrow Requests</a></div></div>
        <div class="kpi-grid">
          <div class="kpi-card"><span class="kpi-label">Total Books</span><span class="kpi-value">${esc(s.total_books)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Available Copies</span><span class="kpi-value">${esc(s.available_copies)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Borrowed Copies</span><span class="kpi-value">${esc(s.borrowed_books)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Pending Borrow Requests</span><span class="kpi-value">${esc(s.pending_borrow_requests)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Pending Extensions</span><span class="kpi-value">${esc(s.pending_extensions)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Overdue Books</span><span class="kpi-value" style="${Number(s.overdue_books) > 0 ? 'color:var(--danger);' : ''}">${esc(s.overdue_books)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Open Lost Reports</span><span class="kpi-value">${esc(s.open_lost_reports)}</span></div>
          <div class="kpi-card"><span class="kpi-label">Registered Students</span><span class="kpi-value">${esc(s.registered_students)}</span></div>
        </div>
        <div class="panel"><div class="panel-head"><h2>Overdue Books (${(data.overdue_books || []).length})</h2><a href="/librarian?section=returns" class="btn btn-secondary btn-sm">Open Return Management</a></div>
          ${ovRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Textbook</th><th>Due Date</th><th>Overdue</th><th>Action</th></tr></thead><tbody>${ovRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No overdue books at this time.</p>'}
        </div>
        <div class="charts-grid-2">
          <div class="panel"><div class="panel-head"><h2>Books by Availability Status</h2></div>${renderBarChart(data.status_breakdown)}</div>
          <div class="panel"><div class="panel-head"><h2>Borrowing Workflow Breakdown</h2></div>${renderBarChart(data.borrow_status_breakdown)}</div>
        </div>
        <div class="panel"><div class="panel-head"><h2>CSE Category Distribution</h2><span style="font-size:0.84rem;color:var(--ink-faint);" class="tabular">${esc(s.available_copies)}/${esc(s.total_copies)} physical copies available</span></div>${renderBarChart(data.category_counts, true)}</div>`;
    } else if (section === 'books') {
      const eb = data.edit_book;
      const editFormHtml = eb
        ? `<div class="panel"><div class="panel-head"><h2>Edit Textbook #${esc(eb.book_id)}: ${esc(eb.title)}</h2><a href="/librarian?section=books" class="btn btn-secondary btn-sm">Cancel Edit</a></div>
          <form method="post" enctype="multipart/form-data" class="form-stack" action="/librarian/books/${esc(eb.book_id)}/edit"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
            <div class="form-row-2"><div class="field"><label>Book Title *</label><input type="text" name="title" class="input" required maxlength="180" value="${esc(eb.title)}"></div><div class="field"><label>Author *</label><input type="text" name="author" class="input" required maxlength="140" value="${esc(eb.author)}"></div></div>
            <div class="form-row-2"><div class="field"><label>Category *</label><select name="category" class="select" required>${data.categories.map((c) => `<option value="${esc(c)}"${eb.category === c ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select></div><div class="field"><label>Total Copies *</label><input type="number" name="total_copies" class="input" required min="0" max="500" value="${esc(eb.total_copies)}"></div></div>
            <div class="form-row-2"><div class="field"><label>Publisher (optional)</label><input type="text" name="publisher" class="input" maxlength="120" value="${esc(eb.publisher || '')}"></div><div class="field"><label>Publication Year (optional)</label><input type="number" name="publication_year" class="input" min="1800" max="2035" value="${esc(eb.publication_year || '')}"></div></div>
            <div class="form-row-2"><div class="field"><label>ISBN (optional)</label><input type="text" name="isbn" class="input" maxlength="32" value="${esc(eb.isbn || '')}"></div><div class="field"><label>Replace Cover Image (optional)</label><input type="file" name="cover_image" class="input" accept=".png,.jpg,.jpeg,.webp" data-preview-target="editCoverPreview"><img id="editCoverPreview" class="upload-preview" alt="Cover preview" hidden></div></div>
            <div class="field"><label>Description *</label><textarea name="description" class="textarea" required maxlength="1500">${esc(eb.description)}</textarea></div>
            <label style="display:flex;align-items:center;gap:8px;font-size:0.9rem;font-weight:500;"><input type="checkbox" name="is_featured" value="1"${eb.is_featured ? ' checked' : ''}> Feature this textbook on the homepage</label>
            <div><button type="submit" class="btn btn-primary">Save Changes</button></div></form></div>`
        : '';
      const rows = data.books
        .map((bk) => `<tr><td class="tabular">#${esc(bk.book_id)}</td><td><strong>${esc(bk.title)}</strong><br><small style="color:var(--ink-faint);">${esc(bk.author)}</small></td><td>${esc(bk.category)}</td><td class="tabular">${esc(bk.available_copies)}/${esc(bk.total_copies)}</td><td><span class="status-text status-${esc(statusSlug(bk.availability_status))}">${esc(bk.availability_status)}</span></td><td>${bk.is_featured ? 'Yes' : 'No'}</td><td><div class="table-actions"><a href="/librarian?section=books&edit_book=${esc(bk.book_id)}" class="btn btn-secondary btn-sm">Edit</a><form method="post" action="/librarian/books/${esc(bk.book_id)}/delete" class="inline-form" data-confirm="Delete '${esc(bk.title)}' from the CSE catalogue? This cannot be undone." data-confirm-title="Delete Textbook"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="btn btn-danger btn-sm">Delete</button></form></div></td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Catalogue Control</span><h1>Manage Books</h1></div><a href="/librarian?section=add-book" class="btn btn-primary btn-sm">Add New Book</a></div>${editFormHtml}<div class="panel"><div class="panel-head"><h2>All CSE Textbooks (${data.books.length})</h2></div><div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Book</th><th>Category</th><th>Copies</th><th>Status</th><th>Featured</th><th>Actions</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
    } else if (section === 'add-book') {
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Catalogue Expansion</span><h1>Add New CSE Textbook</h1></div></div>
        <div class="panel" style="max-width:820px;"><form method="post" enctype="multipart/form-data" class="form-stack" action="/librarian/books/add"><input type="hidden" name="csrf_token" value="${esc(csrf)}">
          <div class="form-row-2"><div class="field"><label>Book Title *</label><input type="text" name="title" class="input" required maxlength="180" placeholder="e.g., Operating System Concepts"></div><div class="field"><label>Author *</label><input type="text" name="author" class="input" required maxlength="140" placeholder="e.g., Abraham Silberschatz"></div></div>
          <div class="form-row-2"><div class="field"><label>CSE Category *</label><select name="category" class="select" required>${data.categories.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select></div><div class="field"><label>Total Physical Copies *</label><input type="number" name="total_copies" class="input" required min="0" max="500" value="3"></div></div>
          <div class="form-row-2"><div class="field"><label>Publisher (optional)</label><input type="text" name="publisher" class="input" maxlength="120" placeholder="Leave blank if unknown"></div><div class="field"><label>Publication Year (optional)</label><input type="number" name="publication_year" class="input" min="1800" max="2035" placeholder="e.g., 2022"></div></div>
          <div class="form-row-2"><div class="field"><label>ISBN (optional)</label><input type="text" name="isbn" class="input" maxlength="32" placeholder="Leave blank if unknown"></div><div class="field"><label>Book Cover Image (optional, PNG/JPG/WEBP)</label><input type="file" name="cover_image" class="input" accept=".png,.jpg,.jpeg,.webp" data-preview-target="newCoverPreview"><img id="newCoverPreview" class="upload-preview" alt="Cover preview" hidden></div></div>
          <div class="field"><label>Description *</label><textarea name="description" class="textarea" required maxlength="1500" placeholder="Concise overview of topics covered for CSE students"></textarea></div>
          <label style="display:flex;align-items:center;gap:8px;font-size:0.9rem;font-weight:500;"><input type="checkbox" name="is_featured" value="1"> Feature this textbook on the homepage</label>
          <div style="display:flex;gap:10px;flex-wrap:wrap;"><button type="submit" class="btn btn-primary btn-lg">Add Textbook to Catalogue</button><a href="/librarian?section=books" class="btn btn-secondary btn-lg">View All Books</a></div></form></div>`;
    } else if (section === 'availability') {
      const rows = data.books
        .map((bk) => {
          const committed = Number(bk.borrowed_copies) + Number(bk.reserved_copies);
          return `<tr><td class="tabular">#${esc(bk.book_id)}</td><td><strong>${esc(bk.title)}</strong><br><small style="color:var(--ink-faint);">${esc(bk.category)}</small></td><td>${esc(bk.author)}</td><td class="tabular">${esc(bk.total_copies)}</td><td class="tabular">${esc(bk.available_copies)}</td><td class="tabular">${committed}</td><td><span class="status-text status-${esc(statusSlug(bk.availability_status))}">${esc(bk.availability_status)}</span></td><td><form method="post" action="/librarian/books/${esc(bk.book_id)}/quantity" class="qty-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="number" name="total_copies" value="${esc(bk.total_copies)}" min="${committed}" max="500" class="input input-qty" aria-label="Total copies for ${esc(bk.title)}"><button type="submit" class="btn btn-primary btn-sm">Update</button></form></td></tr>`;
        })
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Inventory Control</span><h1>Book Availability Management</h1><p style="color:var(--ink-soft);margin:4px 0 0;font-size:0.94rem;">Update total physical quantities. Available copies and status recalculate automatically and cannot go negative or exceed total copies.</p></div></div>
        <div class="panel"><div class="table-scroll"><table class="data-table"><thead><tr><th>Book ID</th><th>Book Title</th><th>Author</th><th>Total</th><th>Available</th><th>Borrowed</th><th>Status</th><th>Update Total Copies</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
    } else if (section === 'borrow-requests') {
      const durOptionsFor = (selectedVal) =>
        (data.allowed_durations || ALLOWED_DURATIONS)
          .map((d) => `<option value="${d}"${Number(selectedVal || 14) === d ? ' selected' : ''}>${d} days</option>`)
          .join('');
      const rows = data.borrowings
        .map((br) => {
          const reqDur = br.requested_duration_days || 14;
          const appDur = br.approved_duration_days || reqDur;
          let acts = '<span style="font-size:0.8rem;color:var(--ink-faint);">Closed</span>';
          if (br.status === 'Pending') {
            acts = `<form method="post" action="/librarian/borrowings/${esc(br.borrowing_id)}/status" class="duration-action-form">
                      <input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="return_section" value="borrow-requests">
                      <select name="approved_duration_days" class="select select-compact" aria-label="Approved duration">${durOptionsFor(appDur)}</select>
                      <button type="submit" name="action" value="approve" class="btn btn-secondary btn-sm">Approve</button>
                      <button type="submit" name="action" value="issue" class="btn btn-primary btn-sm">Issue</button>
                      <button type="submit" name="action" value="reject" class="btn btn-danger btn-sm">Reject</button>
                    </form>`;
          } else if (br.status === 'Approved') {
            acts = `<form method="post" action="/librarian/borrowings/${esc(br.borrowing_id)}/status" class="duration-action-form">
                      <input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="return_section" value="borrow-requests">
                      <select name="approved_duration_days" class="select select-compact" aria-label="Approved duration">${durOptionsFor(appDur)}</select>
                      <button type="submit" name="action" value="issue" class="btn btn-primary btn-sm">Issue</button>
                      <button type="submit" name="action" value="reject" class="btn btn-secondary btn-sm">Reject</button>
                    </form>`;
          } else if (br.status === 'Issued' || br.status === 'Borrowed') {
            acts = `<form method="post" action="/librarian/borrowings/${esc(br.borrowing_id)}/status" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="return_section" value="borrow-requests"><input type="hidden" name="action" value="return"><button type="submit" class="btn btn-gold btn-sm">Mark Returned</button></form>`;
          }
          return `<tr><td class="tabular">#${esc(br.borrowing_id)}</td><td><strong>${esc(br.student_name)}</strong><br><small style="color:var(--ink-faint);">${esc(br.student_email)}</small></td><td><strong>${esc(br.title)}</strong><br><small style="color:var(--ink-faint);">${esc(br.available_copies)}/${esc(br.total_copies)} avail</small></td><td class="tabular">${esc(reqDur)}d req${br.approved_duration_days ? `<br><small style="color:var(--forest);">${esc(br.approved_duration_days)}d appr</small>` : ''}</td><td class="tabular">${esc(br.due_date || '—')}</td><td><span class="status-text status-${esc(statusSlug(br.status))}">${esc(br.status)}</span></td><td>${acts}</td></tr>`;
        })
        .join('');
      const smtpNotice = data.smtp_configured
        ? ''
        : '<div class="smtp-note">SMTP environment variables are not configured yet. Approvals are logged in Email Log under Reports and will deliver real emails once <code>SMTP_HOST</code> and <code>SMTP_FROM_EMAIL</code> are set.</div>';
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Circulation Queue</span><h1>Borrow Requests</h1><p style="color:var(--ink-soft);margin:4px 0 0;font-size:0.92rem;">Review or adjust the student&rsquo;s requested duration (7, 14, 21, or 30 days) before approving or issuing.</p></div></div>${smtpNotice}<div class="panel">${rows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Textbook</th><th>Duration</th><th>Due Date</th><th>Status</th><th>Action</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No borrowing requests submitted yet.</p>'}</div>`;
    } else if (section === 'extensions') {
      const rows = (data.extension_requests || [])
        .map((e) => {
          const acts = e.status === 'Pending'
            ? `<form method="post" action="/librarian/extensions/${esc(e.extension_id)}/review" class="ext-review-form">
                <input type="hidden" name="csrf_token" value="${esc(csrf)}">
                <input type="text" name="librarian_notes" class="input input-compact" maxlength="400" placeholder="Optional note">
                <div class="table-actions">
                  <button type="submit" name="action" value="approve" class="btn btn-primary btn-sm">Approve</button>
                  <button type="submit" name="action" value="reject" class="btn btn-danger btn-sm">Reject</button>
                </div>
              </form>`
            : `<span style="font-size:0.82rem;color:var(--ink-faint);">${esc(e.librarian_notes || 'Reviewed')}</span>`;
          return `<tr><td class="tabular">#${esc(e.extension_id)}</td><td><strong>${esc(e.student_name)}</strong><br><small style="color:var(--ink-faint);">${esc(e.student_email)}</small></td><td><strong>${esc(e.book_title)}</strong></td><td class="tabular">${esc(e.original_due_date)}</td><td class="tabular">+${esc(e.requested_days)}d &rarr; ${esc(e.requested_due_date)}</td><td style="max-width:220px;">${esc(e.reason)}</td><td><span class="status-text status-${esc(statusSlug(e.status))}">${esc(e.status)}</span></td><td>${acts}</td></tr>`;
        })
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Loan Extensions</span><h1>Extension Requests (${(data.extension_requests || []).length})</h1><p style="color:var(--ink-soft);margin:4px 0 0;font-size:0.92rem;">Approving automatically updates the due date and recalculates return reminders.</p></div></div>
        <div class="panel">${rows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Book</th><th>Current Due</th><th>Requested</th><th>Reason</th><th>Status</th><th>Decision</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No return extension requests have been submitted yet.</p>'}</div>`;
    } else if (section === 'lost-reports') {
      const statusOptsFor = (cur) =>
        (data.lost_report_statuses || LOST_REPORT_STATUSES)
          .map((st) => `<option value="${esc(st)}"${cur === st ? ' selected' : ''}>${esc(st)}</option>`)
          .join('');
      const rows = (data.lost_reports || [])
        .map((lr) => `<tr><td class="tabular">#${esc(lr.report_id)}</td><td><strong>${esc(lr.student_name)}</strong><br><small style="color:var(--ink-faint);">${esc(lr.student_email)}</small></td><td><strong>${esc(lr.book_title)}</strong><br><small style="color:var(--ink-faint);">Due ${esc(lr.due_date || '—')}</small></td><td style="max-width:240px;">${esc(lr.description)}</td><td><span class="status-text status-${esc(statusSlug(lr.status))}">${esc(lr.status)}</span></td><td>
          <form method="post" action="/librarian/lost-reports/${esc(lr.report_id)}/respond" class="form-stack" style="min-width:220px;gap:6px;">
            <input type="hidden" name="csrf_token" value="${esc(csrf)}">
            <select name="status" class="select select-compact">${statusOptsFor(lr.status)}</select>
            <textarea name="librarian_response" class="textarea textarea-compact" maxlength="1000" placeholder="Enter response / replacement instructions">${esc(lr.librarian_response || '')}</textarea>
            <button type="submit" class="btn btn-primary btn-sm">Save Update</button>
          </form>
        </td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Incident Resolution</span><h1>Lost Book Reports (${(data.lost_reports || []).length})</h1><p style="color:var(--ink-soft);margin:4px 0 0;font-size:0.92rem;">Update status and send responses visible directly in the student&rsquo;s dashboard.</p></div></div>
        <div class="panel">${rows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Book</th><th>Explanation</th><th>Current Status</th><th>Update &amp; Response</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No lost book reports have been submitted.</p>'}</div>`;
    } else if (section === 'issued' || section === 'returns') {
      const isRet = section === 'returns';
      const rows = data.issued_books
        .map((br) => `<tr${br.is_overdue ? ' class="row-overdue"' : ''}><td class="tabular">#${esc(br.borrowing_id)}</td><td><strong>${esc(br.student_name)}</strong><br><small style="color:var(--ink-faint);">${esc(br.student_email)}</small></td><td><strong>${esc(br.title)}</strong><br><small style="color:var(--ink-faint);">${esc(isRet ? br.category : br.author)}</small></td><td class="tabular">${esc(br.borrow_date || br.request_date)}</td><td class="tabular">${esc(br.due_date || '—')}${br.is_overdue ? `<br><span class="overdue-badge">${esc(br.days_overdue)}d overdue</span>` : ''}</td>${isRet ? '' : `<td><span class="status-text status-issued">${esc(br.status)}</span></td>`}<td><form method="post" action="/librarian/borrowings/${esc(br.borrowing_id)}/status" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="return_section" value="${section}"><input type="hidden" name="action" value="return"><button type="submit" class="btn ${isRet ? 'btn-primary' : 'btn-gold'} btn-sm">${isRet ? 'Mark as Returned' : 'Mark Returned'}</button></form></td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">${isRet ? 'Physical Return Desk' : 'Active Loans'}</span><h1>${isRet ? 'Return Management' : `Issued Books (${data.issued_books.length})`}</h1>${isRet ? '<p style="color:var(--ink-soft);margin:4px 0 0;font-size:0.94rem;">Search issued books by student name or book title. Overdue books are highlighted automatically.</p>' : ''}</div></div>
        <div class="panel"><form method="get" action="/librarian" class="inline-search-bar"><input type="hidden" name="section" value="${section}"><input type="search" name="q" value="${esc(q)}" class="input" placeholder="Search by student name or book title..."><button type="submit" class="btn btn-primary btn-sm">Search</button>${q ? `<a href="/librarian?section=${section}" class="btn btn-secondary btn-sm">Clear</a>` : ''}</form>
        ${rows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Textbook</th><th>Issue Date</th><th>Due Date</th>${isRet ? '' : '<th>Status</th>'}<th>${isRet ? 'Confirm Return' : 'Action'}</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<p style="color:var(--ink-soft);margin:0;">${isRet ? 'All checked-out textbooks have been returned (or none match your search).' : 'No currently issued books match your search.'}</p>`}</div>`;
    } else if (section === 'exchanges') {
      const reqRows = data.exchange_requests
        .map((er) => `<tr><td class="tabular">#${esc(er.request_id)}</td><td><strong>${esc(er.listing_title)}</strong></td><td>${esc(er.owner_name)}</td><td>${esc(er.requester_name)}</td><td>${esc(er.offered_title || 'Not specified')}</td><td class="tabular">${esc(er.request_date)}</td><td><span class="status-text status-${esc(statusSlug(er.status))}">${esc(er.status)}</span></td></tr>`)
        .join('');
      const listRows = data.exchange_listings
        .map((l) => `<tr><td><strong>${esc(l.title)}</strong><br><small style="color:var(--ink-faint);">${esc(l.author)} &middot; ${esc(l.category)}</small></td><td>${esc(l.owner_name)}<br><small style="color:var(--ink-faint);">${esc(l.owner_email)}</small></td><td>${esc(l.condition)}</td><td><span class="status-text status-${esc(statusSlug(l.status))}">${esc(l.status)}</span></td><td>${l.is_reported ? `<strong class="status-text status-rejected">Flagged</strong><br><small>${esc(l.report_reason)}</small>` : '<span style="color:var(--ink-faint);">Clean</span>'}</td><td><div class="table-actions">${l.is_reported ? `<form method="post" action="/librarian/listings/${esc(l.listing_id)}/manage" class="inline-form"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="action" value="dismiss"><button type="submit" class="btn btn-secondary btn-sm">Dismiss</button></form>` : ''}${l.status !== 'Removed' ? `<form method="post" action="/librarian/listings/${esc(l.listing_id)}/manage" class="inline-form" data-confirm="Remove '${esc(l.title)}' from the student exchange?" data-confirm-title="Remove Listing"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><input type="hidden" name="action" value="remove"><button type="submit" class="btn btn-danger btn-sm">Remove</button></form>` : ''}</div></td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Peer-to-Peer Oversight</span><h1>Book Exchange Requests &amp; Listings</h1></div></div>
        <div class="panel"><div class="panel-head"><h2>Student Exchange Requests (${data.exchange_requests.length})</h2></div>${reqRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Listed Book</th><th>Owner</th><th>Requester</th><th>Offered Book</th><th>Date</th><th>Status</th></tr></thead><tbody>${reqRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No peer exchange requests yet.</p>'}</div>
        <div class="panel"><div class="panel-head"><h2>Listed CSE Textbooks (${data.exchange_listings.length})</h2></div><div class="table-scroll"><table class="data-table"><thead><tr><th>Book</th><th>Owner</th><th>Condition</th><th>Status</th><th>Report Flag</th><th>Moderation</th></tr></thead><tbody>${listRows}</tbody></table></div></div>`;
    } else if (section === 'students') {
      const rows = data.students
        .map((u) => `<tr><td class="tabular">#${esc(u.user_id)}</td><td><strong>${esc(u.full_name)}</strong></td><td>${esc(u.email)}</td><td class="tabular">${esc(u.phone || '—')}</td><td class="tabular">${esc(u.active_loans)}</td><td class="tabular">${esc(u.borrow_count)}</td><td class="tabular">${esc(u.listing_count)}</td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Directory</span><h1>Student Management (${data.students.length})</h1></div></div><div class="panel"><div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Full Name</th><th>Email</th><th>Phone</th><th>Active Loans</th><th>Total Borrowings</th><th>Listings</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
    } else {
      const msgRows = data.messages
        .map((m) => `<tr><td><strong>${esc(m.name)}</strong><br><small style="color:var(--ink-faint);">${esc(m.email)}</small></td><td>${esc(m.subject)}</td><td style="max-width:420px;">${esc(m.message)}</td><td class="tabular">${esc(m.created_at)}</td></tr>`)
        .join('');
      const emailRows = (data.email_logs || [])
        .map((em) => `<tr><td class="tabular">#${esc(em.email_id)}</td><td>${esc(em.recipient_email)}</td><td>${esc(em.email_type)}</td><td>${esc(em.subject)}</td><td><span class="status-text status-${em.status === 'sent' ? 'available' : em.status === 'failed' ? 'rejected' : 'pending'}">${esc(em.status)}</span></td><td class="tabular">${esc(em.created_at)}</td></tr>`)
        .join('');
      mainHtml = `<div class="admin-header"><div><span class="eyebrow">Library Analytics</span><h1>Reports, Email Log &amp; Messages</h1></div></div>
        <div class="charts-grid-2">
          <div class="panel"><div class="panel-head"><h2>Inventory Summary</h2></div><table class="data-table"><tbody>
            <tr><td>Total CSE Titles</td><td class="tabular"><strong>${esc(s.total_books)}</strong></td></tr>
            <tr><td>Total Physical Copies</td><td class="tabular"><strong>${esc(s.total_copies)}</strong></td></tr>
            <tr><td>Copies Available on Shelf</td><td class="tabular"><strong>${esc(s.available_copies)}</strong></td></tr>
            <tr><td>Copies Currently Issued</td><td class="tabular"><strong>${esc(s.borrowed_books)}</strong></td></tr>
            <tr><td>Overdue Books</td><td class="tabular"><strong>${esc(s.overdue_books)}</strong></td></tr>
            <tr><td>Registered Students</td><td class="tabular"><strong>${esc(s.registered_students)}</strong></td></tr>
            <tr><td>SMTP Email Delivery</td><td><strong>${data.smtp_configured ? 'Configured' : 'Not configured (env vars needed)'}</strong></td></tr>
          </tbody></table></div>
          <div class="panel"><div class="panel-head"><h2>Borrow Status Breakdown</h2></div>${renderBarChart(data.borrow_status_breakdown)}</div>
        </div>
        <div class="panel"><div class="panel-head"><h2>Email Delivery Log (${(data.email_logs || []).length})</h2></div>${emailRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Recipient</th><th>Type</th><th>Subject</th><th>Status</th><th>Time</th></tr></thead><tbody>${emailRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No approval, reminder, or lost-report response emails have been logged yet.</p>'}</div>
        <div class="panel"><div class="panel-head"><h2>Contact Messages (${data.messages.length})</h2></div>${msgRows ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>From</th><th>Subject</th><th>Message</th><th>Received</th></tr></thead><tbody>${msgRows}</tbody></table></div>` : '<p style="color:var(--ink-soft);margin:0;">No contact messages have been submitted yet.</p>'}</div>`;
    }

    const bodyHtml = `<div class="admin-shell">
      <aside class="admin-sidebar" aria-label="Librarian navigation">
        <div class="sidebar-brand"><span class="eyebrow" style="color:var(--gold-bright);margin-bottom:4px;">Librarian Console</span><div class="sidebar-user">${esc(req.bb.user.full_name)}</div><div class="sidebar-role">CSE Library Administrator</div></div>
        <nav class="sidebar-nav">
          <a href="/librarian?section=overview" class="${sl('overview')}">Dashboard Overview</a>
          <a href="/librarian?section=books" class="${sl('books')}">Manage Books</a>
          <a href="/librarian?section=add-book" class="${sl('add-book')}">Add New Book</a>
          <a href="/librarian?section=availability" class="${sl('availability')}">Book Availability</a>
          <a href="/librarian?section=borrow-requests" class="${sl('borrow-requests')}"><span>Borrow Requests</span>${s.pending_borrow_requests ? `<span class="sidebar-count">${esc(s.pending_borrow_requests)}</span>` : ''}</a>
          <a href="/librarian?section=extensions" class="${sl('extensions')}"><span>Extension Requests</span>${s.pending_extensions ? `<span class="sidebar-count">${esc(s.pending_extensions)}</span>` : ''}</a>
          <a href="/librarian?section=issued" class="${sl('issued')}">Issued Books</a>
          <a href="/librarian?section=returns" class="${sl('returns')}">Return Management</a>
          <a href="/librarian?section=lost-reports" class="${sl('lost-reports')}"><span>Lost Book Reports</span>${s.open_lost_reports ? `<span class="sidebar-count">${esc(s.open_lost_reports)}</span>` : ''}</a>
          <a href="/librarian?section=exchanges" class="${sl('exchanges')}">Book Exchange Requests</a>
          <a href="/librarian?section=students" class="${sl('students')}">Student Management</a>
          <a href="/librarian?section=reports" class="${sl('reports')}">Reports &amp; Email Log</a>
        </nav>
        <div class="sidebar-footer">
          <a href="/explore" class="sidebar-link" style="font-size:0.84rem;">View Public Catalogue</a>
          <form method="post" action="/logout"><input type="hidden" name="csrf_token" value="${esc(csrf)}"><button type="submit" class="sidebar-logout">Logout</button></form>
        </div>
      </aside>
      <div class="admin-main">${mainHtml}</div>
    </div>`;

    res.send(renderLayout({ title: 'Librarian Dashboard — BookBridge CSE', activePath: '/librarian', user: req.bb.user, hasAdmin: req.bb.hasAdmin, csrf, flashes: popFlashes(req.bb.sess), bodyHtml }));
  } catch (err) { next(err); }
});

app.post(['/librarian/books/add', '/admin/books/add'], handleUpload('cover_image'), async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    if (req.uploadError) { flash(req.bb.sess, req.uploadError, 'error'); return res.redirect('/librarian?section=add-book'); }
    const result = await runBridge('admin_add_book', { ...req.body, cover_name: req.file?.originalname || '', cover_b64: req.file ? req.file.buffer.toString('base64') : '' });
    flash(req.bb.sess, result.message || 'Could not add book.', result.ok ? 'success' : 'error');
    return res.redirect(result.ok ? '/librarian?section=books' : '/librarian?section=add-book');
  } catch (err) { next(err); }
});

app.post(['/librarian/books/:bookId/edit', '/admin/books/:bookId/edit'], handleUpload('cover_image'), async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    if (req.uploadError) { flash(req.bb.sess, req.uploadError, 'error'); return res.redirect(`/librarian?section=books&edit_book=${encodeURIComponent(req.params.bookId)}`); }
    const result = await runBridge('admin_edit_book', { ...req.body, book_id: Number(req.params.bookId), cover_name: req.file?.originalname || '', cover_b64: req.file ? req.file.buffer.toString('base64') : '' });
    flash(req.bb.sess, result.message || 'Could not update book.', result.ok ? 'success' : 'error');
    return res.redirect('/librarian?section=books');
  } catch (err) { next(err); }
});

app.post(['/librarian/books/:bookId/quantity', '/admin/books/:bookId/quantity'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const result = await runBridge('admin_update_quantity', { book_id: Number(req.params.bookId), total_copies: req.body.total_copies });
    flash(req.bb.sess, result.message || 'Could not update quantity.', result.ok ? 'success' : 'error');
    return res.redirect('/librarian?section=availability');
  } catch (err) { next(err); }
});

app.post(['/librarian/books/:bookId/delete', '/admin/books/:bookId/delete'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const result = await runBridge('admin_delete_book', { book_id: Number(req.params.bookId) });
    flash(req.bb.sess, result.message || 'Could not delete book.', result.ok ? 'success' : 'error');
    return res.redirect('/librarian?section=books');
  } catch (err) { next(err); }
});

app.post(['/librarian/borrowings/:borrowingId/status', '/admin/borrowings/:borrowingId/status'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const retSec = String(req.body.return_section || 'borrow-requests');
    const result = await runBridge('admin_borrowing_status', {
      borrowing_id: Number(req.params.borrowingId),
      action: req.body.action || '',
      approved_duration_days: req.body.approved_duration_days || '',
    });
    flash(req.bb.sess, result.message || 'Could not update borrowing.', result.ok ? 'success' : 'error');
    return res.redirect(`/librarian?section=${encodeURIComponent(retSec)}`);
  } catch (err) { next(err); }
});

app.post(['/librarian/extensions/:extensionId/review', '/admin/extensions/:extensionId/review'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const result = await runBridge('admin_review_extension', {
      extension_id: Number(req.params.extensionId),
      action: req.body.action || '',
      librarian_notes: req.body.librarian_notes || req.body.librarian_note || '',
    });
    flash(req.bb.sess, result.message || 'Could not review extension request.', result.ok ? 'success' : 'error');
    return res.redirect('/librarian?section=extensions');
  } catch (err) { next(err); }
});

app.post(['/librarian/lost-reports/:reportId/respond', '/admin/lost-reports/:reportId/respond'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const result = await runBridge('admin_respond_lost_report', {
      report_id: Number(req.params.reportId),
      status: req.body.status || 'Under Review',
      librarian_response: req.body.librarian_response || '',
    });
    flash(
      req.bb.sess,
      result.message || 'Could not update lost book report.',
      !result.ok ? 'error' : (result.email_status === 'sent' ? 'success' : 'warning')
    );
    return res.redirect('/librarian?section=lost-reports');
  } catch (err) { next(err); }
});

app.post(['/librarian/listings/:listingId/manage', '/admin/listings/:listingId/manage'], async (req, res, next) => {
  try {
    if (!checkCsrfOrAbort(req, res) || !requireAdmin(req, res)) return;
    const result = await runBridge('admin_manage_listing', { listing_id: Number(req.params.listingId), action: req.body.action || '' });
    flash(req.bb.sess, result.message || 'Could not moderate listing.', result.ok ? 'success' : 'error');
    return res.redirect('/librarian?section=exchanges');
  } catch (err) { next(err); }
});

app.use((req, res) => renderErrorPage(res, req.bb || { user: null, hasAdmin: true, sess: { csrf_token: '', flashes: [] } }, 404, 'Page Not Found', 'The requested textbook or page could not be found.'));
app.use((err, req, res, _next) => {
  console.error('Server error:', err);
  renderErrorPage(res, req.bb || { user: null, hasAdmin: true, sess: { csrf_token: '', flashes: [] } }, 500, 'Server Error', 'Something went wrong. Please try again.');
});

app.listen(PORT, '0.0.0.0', () => {
  console.log(`BookBridge CSE preview running on http://localhost:${PORT}`);
  runBridge('sync_notifications').catch(() => {});
  const reminderTimer = setInterval(() => {
    runBridge('sync_notifications').catch(() => {});
  }, 3600 * 1000);
  if (typeof reminderTimer.unref === 'function') reminderTimer.unref();
});
