/**
 * AI Studio Preview Bridge (Port 3000)
 *
 * The primary BookBridge backend is Python + Flask + SQLite (app.py + backend/).
 * Because Flask is not preinstalled in this preview container, server.js serves
 * the exact same static/ assets and reads/writes database/library.db via preview_db.py.
 */

import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import express from 'express';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const app = express();
const PORT = Number(process.env.PORT) || 3000;
const HOST = '0.0.0.0';

const CATEGORIES = [
  'C Programming',
  'Python Programming',
  'Java Programming',
  'Data Structures and Algorithms',
  'Database Management Systems',
  'Operating Systems',
  'Computer Networks',
  'Computer Organization and Architecture',
  'Software Engineering',
  'Web Development',
  'Artificial Intelligence and Machine Learning',
  'Interview and Placement Preparation',
];
const PALETTES = [
  ['#0F294A', '#E2EEFA'],
  ['#163A63', '#DCEBFA'],
  ['#1E3A5F', '#EFF6FF'],
  ['#234E70', '#E6F1FA'],
  ['#1B314C', '#DBEAFE'],
  ['#122B46', '#E0F2FE'],
];

const SESSION_SECRET = process.env.SECRET_KEY || crypto.randomBytes(32).toString('hex');
const sessions = new Map();

app.set('trust proxy', 1);
app.use(express.urlencoded({ extended: true }));
app.use(express.json());
app.use((_req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
  next();
});
app.use('/static', express.static(path.join(__dirname, 'static')));
app.use('/uploads', express.static(path.join(__dirname, 'uploads')));

function dbCall(payload) {
  return new Promise((resolve, reject) => {
    const child = execFile('python3', [path.join(__dirname, 'preview_db.py')], { cwd: __dirname, maxBuffer: 5 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) return reject(new Error(stderr || err.message));
      try { resolve(JSON.parse(stdout)); } catch (e) { reject(e); }
    });
    child.stdin.write(JSON.stringify(payload));
    child.stdin.end();
  });
}

function esc(v) {
  return String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

function safeNext(target, fallback) {
  const s = String(target || '');
  return s.startsWith('/') && !s.startsWith('//') && !s.includes('\\') ? s : fallback;
}

function coverUrl(p) {
  const c = String(p || '').trim().replace(/^\/+/, '');
  return c.startsWith('static/') || c.startsWith('uploads/') ? `/${c}` : '';
}

function palette(title) {
  let s = 0;
  for (const ch of String(title || 'BookBridge')) s += ch.charCodeAt(0);
  const [bg, ink] = PALETTES[s % PALETTES.length];
  return { bg, ink };
}

function parseCookies(h = '') {
  const out = {};
  for (const part of h.split(';')) {
    const i = part.indexOf('=');
    if (i > 0) out[part.slice(0, i).trim()] = decodeURIComponent(part.slice(i + 1).trim());
  }
  return out;
}

function sign(sid) {
  return `${sid}.${crypto.createHmac('sha256', SESSION_SECRET).update(sid).digest('hex')}`;
}

function verify(raw) {
  if (!raw || !raw.includes('.')) return null;
  const [sid, sig] = raw.split('.', 2);
  const exp = crypto.createHmac('sha256', SESSION_SECRET).update(sid).digest('hex');
  return sig.length === exp.length && crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(exp)) ? sid : null;
}

function getSession(req, res) {
  const cookies = parseCookies(req.headers.cookie || '');
  let sid = verify(cookies.bb_cse_session);
  let sess = sid ? sessions.get(sid) : null;
  if (!sess) {
    sid = crypto.randomBytes(24).toString('hex');
    sess = { csrf: crypto.randomBytes(24).toString('hex'), student_id: null, librarian_id: null, flashes: [] };
    sessions.set(sid, sess);
    res.setHeader('Set-Cookie', `bb_cse_session=${encodeURIComponent(sign(sid))}; Path=/; HttpOnly; Secure; SameSite=None; Partitioned`);
  }
  return { sid, sess };
}

function addFlash(sess, msg, category = 'success') { sess.flashes.push({ msg, category }); }

async function loadCtx(req, res) {
  const { sid, sess } = getSession(req, res);
  const data = await dbCall({ action: 'get_context', student_id: sess.student_id, librarian_id: sess.librarian_id });
  if (sess.student_id && !data.student) sess.student_id = null;
  if (sess.librarian_id && !data.librarian) sess.librarian_id = null;
  return {
    sid,
    sess,
    student: data.student,
    librarian: data.librarian,
    hasLibrarian: data.has_librarian,
    info: data.library_info,
    flashes: sess.flashes.splice(0),
    path: req.path,
  };
}

function coverHtml(img, title, author, category, large = false) {
  const src = coverUrl(img);
  if (src) return `<img src="${esc(src)}" alt="${esc(title)} cover" loading="lazy" referrerpolicy="no-referrer">`;
  const { bg, ink } = palette(title);
  return `<div class="book-cover-cloth" style="background-color:${bg};color:${ink};${large ? 'padding:1.9rem 1.6rem;' : ''}">
    <span class="cloth-spine"></span><span class="cloth-cat">${esc(category)}</span>
    <span class="cloth-title" style="${large ? 'font-size:1.65rem;' : ''}">${esc(title)}</span>
    <span class="cloth-author" style="${large ? 'font-size:0.92rem;' : ''}">${esc(author)}</span>
  </div>`;
}

function cardHtml(b) {
  const st = b.availability_status;
  const avail = Number(b.available_copies ?? 0);
  const total = Number(b.total_copies ?? avail);
  return `<article class="book-card">
    <a href="/books/${b.book_id}" class="book-cover-frame">${coverHtml(b.cover_image, b.title, b.author, b.category)}</a>
    <div class="book-card-body">
      <div class="book-meta-line"><span>${esc(b.category)}</span><span aria-hidden="true">·</span><span class="status-text status-${esc(st.toLowerCase())}">${esc(st)}</span></div>
      <h3 class="book-card-title"><a href="/books/${b.book_id}">${esc(b.title)}</a></h3>
      <p class="book-card-author">${esc(b.author)}</p>
      <div class="copy-meta-line"><span class="tabular">${avail}/${total} copies available</span><span class="shelf-code">${esc(b.shelf_location || '')}</span></div>
      <div class="book-card-actions">
        <a href="/books/${b.book_id}" class="btn btn-secondary btn-sm">View Details</a>
        ${avail > 0 ? `<a href="/books/${b.book_id}/borrow" class="btn btn-primary btn-sm">Request Book</a>` : `<span class="btn btn-ghost btn-sm" aria-disabled="true">No Copies</span>`}
      </div>
    </div>
  </article>`;
}

function page(ctx, title, body) {
  const flashes = ctx.flashes.length ? `<div class="flash-stack" role="status">${ctx.flashes.map((f) => `<div class="flash-item flash-${esc(f.category)}"><span>${esc(f.msg)}</span><button type="button" class="flash-dismiss">&times;</button></div>`).join('')}</div>` : '';
  let navRight = `<a href="/student/login" class="btn btn-secondary btn-sm">Student Login</a><a href="/librarian/login" class="btn btn-primary btn-sm">Librarian Login</a>`;
  if (ctx.librarian) {
    navRight = `<a href="/librarian" class="btn btn-primary btn-sm">Librarian Desk</a><form method="post" action="/librarian/logout"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><button type="submit" class="btn btn-ghost btn-sm">Logout</button></form>`;
  } else if (ctx.student) {
    navRight = `<a href="/student/dashboard" class="btn btn-secondary btn-sm">Student Dashboard</a><form method="post" action="/student/logout"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><button type="submit" class="btn btn-ghost btn-sm">Logout</button></form>`;
  }
  const myBooksHref = ctx.student ? '/student/dashboard' : '/my-books';
  const mobileAuth = ctx.librarian
    ? `<a href="/librarian" class="btn btn-primary btn-block" style="margin-bottom:0.5rem;">Librarian Desk</a><form method="post" action="/librarian/logout"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><button class="btn btn-secondary btn-block">Logout</button></form>`
    : ctx.student
      ? `<a href="/student/dashboard" class="btn btn-primary btn-block" style="margin-bottom:0.5rem;">Student Dashboard</a><form method="post" action="/student/logout"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><button class="btn btn-secondary btn-block">Logout</button></form>`
      : `<a href="/student/login" class="btn btn-secondary btn-block" style="margin-bottom:0.5rem;">Student Login</a><a href="/librarian/login" class="btn btn-primary btn-block">Librarian Login</a>`;

  return `<!DOCTYPE html><html lang="en"><head>
    <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="csrf-token" content="${esc(ctx.sess.csrf)}"><title>${esc(title)}</title>
    <link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="/static/css/style.css">
  </head><body>
    <header class="site-header"><nav class="navbar">
      <a href="/" class="brand-mark"><svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5.5A2.5 2.5 0 0 1 4.5 3H12v18H4.5A2.5 2.5 0 0 0 2 23V5.5z"/><path d="M22 5.5A2.5 2.5 0 0 0 19.5 3H12v18h7.5a2.5 2.5 0 0 1 2.5 2V5.5z"/></svg><span>BookBridge</span></a>
      <ul class="nav-links">
        <li><a href="/" class="${ctx.path === '/' ? 'active' : ''}">Home</a></li>
        <li><a href="/explore" class="${ctx.path.startsWith('/explore') || ctx.path.startsWith('/books') ? 'active' : ''}">Explore Books</a></li>
        <li><a href="/#collection-info">Library Counter</a></li>
        <li><a href="${myBooksHref}" class="${ctx.path === '/my-books' || ctx.path.startsWith('/student/dashboard') ? 'active' : ''}">My Books</a></li>
        <li><a href="/about" class="${ctx.path === '/about' ? 'active' : ''}">About</a></li>
      </ul>
      <div class="nav-actions">${navRight}</div>
      <button type="button" class="mobile-menu-btn" id="mobileMenuBtn" aria-label="Open menu" aria-expanded="false"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="20" y2="17"/></svg></button>
    </nav><div class="mobile-drawer" id="mobileDrawer">
      <ul><li><a href="/">Home</a></li><li><a href="/explore">Explore Books</a></li><li><a href="/#collection-info">Library Counter</a></li><li><a href="${myBooksHref}">My Books</a></li><li><a href="/about">About</a></li></ul>
      ${mobileAuth}
    </div></header>
    ${flashes}<main>${body}</main>
    <footer class="site-footer"><div class="container"><div class="footer-grid">
      <div class="footer-col"><a href="/" class="footer-brand">BookBridge</a><p>Connected directly to the college library. Students reserve CSE books online and collect or return physical copies at the designated counter.</p></div>
      <div class="footer-col"><h4>Quick Links</h4><ul><li><a href="/">Home</a></li><li><a href="/explore">Explore Books</a></li><li><a href="/student/login">Student Login</a></li><li><a href="/student/register">Student Register</a></li><li><a href="/librarian/login">Librarian Login</a></li></ul></div>
      <div class="footer-col"><h4>Popular Subjects</h4><ul>${CATEGORIES.slice(0, 5).map((c) => `<li><a href="/explore?category=${encodeURIComponent(c)}">${esc(c)}</a></li>`).join('')}</ul></div>
      <div class="footer-col"><h4>Physical Library Desk</h4><p>${esc(ctx.info.counter_location)}</p><p>${esc(ctx.info.contact_email)}</p><p>${esc(ctx.info.opening_hours)}</p></div>
    </div><div class="footer-bottom"><p>© ${new Date().getFullYear()} BookBridge — CSE Digital Library &amp; College Library Book Exchange System.</p><p>Built with Python, Flask &amp; SQLite</p></div></div></footer>
    <div class="modal-backdrop" id="confirmModal"><div class="modal-dialog"><h3 id="confirmModalTitle">Confirm</h3><p id="confirmModalMessage">Are you sure?</p><div class="modal-actions"><button type="button" class="btn btn-ghost btn-sm" id="confirmModalCancel">Cancel</button><button type="button" class="btn btn-danger btn-sm" id="confirmModalAccept">Confirm</button></div></div></div>
    <script src="/static/js/script.js"></script>
  </body></html>`;
}

app.use((req, res, next) => {
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(req.method)) {
    const { sess } = getSession(req, res);
    const origin = req.headers.origin;
    const host = req.headers['x-forwarded-host'] || req.headers.host;
    if (origin && host) {
      try { if (new URL(origin).host !== host) return res.status(400).send('Invalid origin.'); } catch { return res.status(400).send('Invalid origin.'); }
    }
    const sent = String(req.body?.csrf_token || req.headers['x-csrf-token'] || '');
    if (!sent || sent.length !== sess.csrf.length || !crypto.timingSafeEqual(Buffer.from(sent), Buffer.from(sess.csrf))) {
      return res.status(400).send('Invalid form token. Please refresh and try again.');
    }
  }
  next();
});

// ---------------------------------------------------------------------------
// Public Routes
// ---------------------------------------------------------------------------

app.get('/', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const d = await dbCall({ action: 'home' });
  const info = d.library_info;
  res.send(page(ctx, 'BookBridge — CSE Digital Library & College Library Book Exchange', `
    <section class="hero"><img src="/static/images/cse_hero_library.jpg" alt="Modern CSE college library" class="hero-media" referrerpolicy="no-referrer"><div class="hero-scrim"></div>
      <div class="hero-content"><div class="hero-inner">
        <p class="hero-eyebrow">BookBridge · Connected to the Physical College Library</p>
        <h1>Your Gateway to Computer Science Knowledge.</h1>
        <p class="hero-subtitle">Explore CSE textbooks, check live physical copy availability, reserve online, and collect or return books directly at the college library counter.</p>
        <form method="get" action="/explore" class="hero-search"><input type="text" name="q" placeholder="Search by title, author, subject, or shelf (e.g. Algorithms, CSE-DSA-202)..."><button type="submit" class="btn btn-primary">Search</button></form>
        <div class="hero-actions"><a href="/explore" class="btn btn-light">Explore Books</a>${ctx.student ? '<a href="/student/dashboard" class="btn hero-outline-btn">Student Dashboard</a>' : '<a href="/student/register" class="btn hero-outline-btn">Register as Student</a>'}</div>
      </div></div>
    </section>
    <section class="stats-strip"><div class="container"><div class="stats-grid">
      <div class="stat-cell"><div class="stat-value">${d.total_books}</div><div class="stat-label">Registered CSE Titles</div></div>
      <div class="stat-cell"><div class="stat-value">${d.available_copies}</div><div class="stat-label">Physical Copies Available</div></div>
      <div class="stat-cell"><div class="stat-value">${d.total_copies}</div><div class="stat-label">Total Library Copies</div></div>
      <div class="stat-cell"><div class="stat-value">${CATEGORIES.length}</div><div class="stat-label">CSE Subject Categories</div></div>
    </div></div></section>
    <section class="section"><div class="container">
      <div class="section-header-row"><div><p class="section-kicker">Recommended Reads</p><h2 class="section-heading">Featured Books</h2><p class="section-subtitle">Core textbooks and practical references stocked physically in our CSE department library.</p></div><a href="/explore" class="text-link">View all ${d.total_books} books &rarr;</a></div>
      <div class="book-grid">${d.featured_books.map(cardHtml).join('')}</div>
    </div></section>
    <section class="section section-blue" id="collection-info"><div class="container">
      <div class="section-header-row" style="margin-bottom:1.5rem;"><div><p class="section-kicker">Physical College Library</p><h2 class="section-heading">Library Collection &amp; Return Information</h2></div></div>
      <div class="collection-banner"><p>${esc(info.banner_text)}</p></div>
      <div class="collection-cards">
        <div class="collection-card"><h3>Opening Hours &amp; Counter</h3><p><strong>${esc(info.counter_location)}</strong></p><p style="margin-top:0.35rem;">${esc(info.opening_hours)}</p><p style="margin-top:0.35rem;font-size:0.84rem;">Desk Email: ${esc(info.contact_email)} · Standard Loan: ${esc(info.loan_duration_days)} days</p></div>
        <div class="collection-card"><h3>Collection Instructions</h3><p>${esc(info.collection_instructions)}</p></div>
        <div class="collection-card"><h3>Return Instructions</h3><p>${esc(info.return_instructions)}</p></div>
      </div>
      <div class="workflow-steps">
        <div class="workflow-step"><span class="workflow-num">01–02</span><h4>Search &amp; Request</h4><p>Find an available CSE book and submit a borrowing request online.</p></div>
        <div class="workflow-step"><span class="workflow-num">03–04</span><h4>Librarian Review</h4><p>Librarian reviews inventory and approves (reserving 1 copy) or rejects.</p></div>
        <div class="workflow-step"><span class="workflow-num">05</span><h4>Visit Counter</h4><p>Bring your College ID card to the designated CSE library counter.</p></div>
        <div class="workflow-step"><span class="workflow-num">06–07</span><h4>Verify &amp; Handover</h4><p>Librarian verifies your ID, sets the return date, and hands over the book.</p></div>
        <div class="workflow-step"><span class="workflow-num">08–10</span><h4>Return &amp; Restock</h4><p>Return physically to the desk; librarian marks Returned and copies update.</p></div>
      </div>
    </div></section>
    <section class="section" id="categories"><div class="container">
      <div class="section-header-row"><div><p class="section-kicker">Browse by Subject</p><h2 class="section-heading">Popular Categories</h2><p class="section-subtitle">Pick any Computer Science subject to jump straight to matching books.</p></div></div>
      <div class="category-grid">${CATEGORIES.map((c) => `<a href="/explore?category=${encodeURIComponent(c)}" class="category-tile"><span class="category-name">${esc(c)}</span><span class="category-count">${d.category_counts[c] || 0} ${(d.category_counts[c] || 0) === 1 ? 'book' : 'books'}</span></a>`).join('')}</div>
    </div></section>
    <section class="section section-white"><div class="container">
      <div class="section-header-row"><div><p class="section-kicker">Latest Additions</p><h2 class="section-heading">Recently Added Books</h2><p class="section-subtitle">The newest physical titles added to the BookBridge CSE catalog.</p></div><a href="/explore?sort=newest" class="text-link">See newest first &rarr;</a></div>
      <div class="book-grid">${d.recent_books.map(cardHtml).join('')}</div>
    </div></section>`));
});

app.get('/api/books', async (req, res) => {
  const d = await dbCall({ action: 'list_books', q: req.query.q || '', category: req.query.category || '', availability: req.query.availability || '', sort: req.query.sort || 'az' });
  res.json({ count: d.books.length, books: d.books.map((b) => { const p = palette(b.title); return { ...b, cover_url: coverUrl(b.cover_image), palette_bg: p.bg, palette_ink: p.ink, detail_url: `/books/${b.book_id}`, borrow_url: `/books/${b.book_id}/borrow` }; }) });
});

app.get('/explore', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const q = String(req.query.q || '').trim(), cat = String(req.query.category || '').trim(), avail = String(req.query.availability || '').trim(), sort = String(req.query.sort || 'az').trim();
  const d = await dbCall({ action: 'list_books', q, category: cat, availability: avail, sort });
  res.send(page(ctx, 'Explore Books — BookBridge', `
    <section class="page-header"><div class="container"><p class="section-kicker">Physical Library Catalog</p><h1>Explore Books</h1><p>Search by title, author, subject, or shelf number. Check live physical copy availability before submitting a request.</p></div></section>
    <section class="section"><div class="container">
      <form id="exploreFilterForm" method="get" action="/explore" class="filter-bar">
        <div class="search-field"><input type="text" id="exploreSearchInput" name="q" value="${esc(q)}" placeholder="Search by title, author, subject, or shelf..." autocomplete="off"><button type="button" id="exploreSearchClear" class="search-clear-btn" ${q ? '' : 'hidden'}>&times;</button><button type="submit" class="search-submit-btn"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/></svg></button></div>
        <select id="exploreCategorySelect" name="category" class="filter-select"><option value="">All Categories</option>${CATEGORIES.map((c) => `<option value="${esc(c)}" ${cat.toLowerCase() === c.toLowerCase() ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
        <select id="exploreAvailabilitySelect" name="availability" class="filter-select"><option value="">All Availability</option><option value="Available" ${avail === 'Available' ? 'selected' : ''}>Available</option><option value="Borrowed" ${avail === 'Borrowed' ? 'selected' : ''}>All Copies Out</option><option value="Unavailable" ${avail === 'Unavailable' ? 'selected' : ''}>Unavailable</option></select>
        <select id="exploreSortSelect" name="sort" class="filter-select"><option value="az" ${sort === 'az' ? 'selected' : ''}>Title: A to Z</option><option value="za" ${sort === 'za' ? 'selected' : ''}>Title: Z to A</option><option value="available" ${sort === 'available' ? 'selected' : ''}>Most Copies Available</option><option value="newest" ${sort === 'newest' ? 'selected' : ''}>Recently Added</option><option value="year" ${sort === 'year' ? 'selected' : ''}>Publication Year</option></select>
        <button type="button" id="resetFiltersBtn" class="btn btn-ghost">Reset</button>
      </form>
      <div class="results-bar"><span id="exploreResultsCount" class="tabular">${d.books.length} ${d.books.length === 1 ? 'book' : 'books'} found</span><a href="${ctx.student ? '/student/dashboard' : '/my-books'}" class="text-link">Check my borrow requests &rarr;</a></div>
      <div class="book-grid" id="exploreBooksGrid" ${d.books.length ? '' : 'hidden'}>${d.books.map(cardHtml).join('')}</div>
      <div class="empty-state" id="exploreEmptyState" ${d.books.length ? 'hidden' : ''}><h3>No books found</h3><p>Try clearing the search box to browse all CSE books.</p><a href="/explore" class="btn btn-primary btn-sm">Show All Books</a></div>
    </div></section>`));
});

app.get('/books/:id', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const d = await dbCall({ action: 'book_details', book_id: Number(req.params.id), student_id: ctx.student?.student_id || null });
  if (!d.ok) return res.status(404).send(page(ctx, 'Not Found', '<section class="section"><div class="container" style="text-align:center;"><h1>Book Not Found</h1></div></section>'));
  const b = d.book;
  const ar = d.active_request;
  res.send(page(ctx, `${b.title} — BookBridge`, `<section class="section"><div class="container">
    <nav class="breadcrumb"><a href="/">Home</a><span>/</span><a href="/explore">Explore Books</a><span>/</span><a href="/explore?category=${encodeURIComponent(b.category)}">${esc(b.category)}</a><span>/</span><span>${esc(b.title)}</span></nav>
    <div class="detail-grid">
      <div class="detail-cover">${coverHtml(b.cover_image, b.title, b.author, b.category, true)}</div>
      <div class="detail-info">
        <div class="book-meta-line" style="margin-bottom:0.65rem;"><span>${esc(b.category)}</span><span>·</span><span class="status-text status-${esc(b.availability_status.toLowerCase())}">${esc(b.availability_status)}</span><span>·</span><span class="shelf-code">Shelf ${esc(b.shelf_location)}</span></div>
        <h1>${esc(b.title)}</h1><p class="detail-author">by ${esc(b.author)}</p><p class="detail-description">${esc(b.description)}</p>
        <div class="inventory-grid">
          <div class="inventory-cell"><span class="inv-label">Total Copies</span><span class="inv-num">${b.total_copies}</span></div>
          <div class="inventory-cell"><span class="inv-label">Available</span><span class="inv-num" style="color:${b.available_copies > 0 ? 'var(--status-ok)' : 'var(--status-err)'};">${b.available_copies}</span></div>
          <div class="inventory-cell"><span class="inv-label">Reserved</span><span class="inv-num">${b.reserved_copies}</span></div>
          <div class="inventory-cell"><span class="inv-label">Borrowed</span><span class="inv-num">${b.borrowed_copies}</span></div>
        </div>
        <dl class="meta-dl">
          <div><dt>Book ID</dt><dd class="tabular">#${b.book_id}</dd></div>
          <div><dt>Shelf Location</dt><dd class="shelf-code">${esc(b.shelf_location)}</dd></div>
          <div><dt>Publisher</dt><dd>${esc(b.publisher || 'N/A')}</dd></div>
          <div><dt>Publication Year</dt><dd class="tabular">${esc(b.publication_year || 'N/A')}</dd></div>
          <div><dt>ISBN</dt><dd class="tabular">${esc(b.isbn || 'N/A')}</dd></div>
          <div><dt>Collection Desk</dt><dd>${esc(ctx.info.counter_location)}</dd></div>
        </dl>
        <div class="notice-bar"><strong>Physical Collection Only:</strong> No PDFs or online delivery. After librarian approval, visit <strong>${esc(ctx.info.counter_location)}</strong> with your College ID card to collect from shelf <strong>${esc(b.shelf_location)}</strong>.</div>
        <div class="detail-actions">
          ${ar ? `<a href="/student/dashboard" class="btn btn-secondary">Active Request #${ar.request_id} (${esc(ar.status)})</a>` : b.available_copies > 0 ? `<a href="/books/${b.book_id}/borrow" class="btn btn-primary">Request Physical Borrowing</a>` : `<button class="btn btn-ghost" disabled>No Copies Currently Available</button>`}
          <a href="/explore?category=${encodeURIComponent(b.category)}" class="btn btn-secondary">More in ${esc(b.category)}</a>
        </div>
      </div>
    </div>
  </div></section>`));
});

app.get('/books/:id/borrow', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (!ctx.student) {
    addFlash(ctx.sess, 'Please sign in or register as a student to request a physical book.', 'warning');
    return res.redirect(`/student/login?next=${encodeURIComponent(`/books/${req.params.id}/borrow`)}`);
  }
  const d = await dbCall({ action: 'book_details', book_id: Number(req.params.id), student_id: ctx.student.student_id });
  if (!d.ok) return res.status(404).send(page(ctx, 'Not Found', '<section class="section"><div class="container"><h1>Book Not Found</h1></div></section>'));
  const b = d.book;
  res.send(page(ctx, `Request ${b.title} — BookBridge`, `<div class="form-wrap">
    <nav class="breadcrumb"><a href="/explore">Explore Books</a><span>/</span><a href="/books/${b.book_id}">${esc(b.title)}</a><span>/</span><span>Request Borrowing</span></nav>
    <div class="form-panel"><p class="section-kicker">Step 2 · Submit Borrowing Request</p><h1 style="font-size:1.65rem;">Request Physical Book Copy</h1><p class="form-lead">Your request is saved as <strong>Pending</strong>. Copies are only reserved after librarian approval and handed over physically at the college library counter.</p>
      <div class="book-mini-banner"><div class="mini-cover">${coverHtml(b.cover_image, b.title, b.author, b.category)}</div><div><div style="font-weight:700;color:var(--navy);">${esc(b.title)}</div><div style="font-size:0.86rem;color:var(--ink-muted);">${esc(b.author)} · ${esc(b.category)}</div><div style="font-size:0.82rem;margin-top:0.15rem;"><span class="tabular" style="font-weight:600;color:${b.available_copies > 0 ? 'var(--status-ok)' : 'var(--status-err)'};">${b.available_copies}/${b.total_copies} copies available</span> · <span class="shelf-code">Shelf ${esc(b.shelf_location)}</span></div></div></div>
      ${b.available_copies <= 0 ? '<div class="flash-item flash-error"><span>All physical copies are currently reserved or borrowed.</span></div>' : `
        <div class="notice-bar"><strong>Requesting as:</strong> ${esc(ctx.student.full_name)} (${esc(ctx.student.usn)}) · ${esc(ctx.student.email)}<br><strong>Pickup Desk:</strong> ${esc(ctx.info.counter_location)} · ${esc(ctx.info.opening_hours)}</div>
        <form method="post" action="/books/${b.book_id}/borrow"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
          <div class="form-group"><label for="notes">Notes for the Librarian (optional)</label><textarea id="notes" name="notes" placeholder="e.g. Need for lab exam; will visit counter tomorrow..."></textarea></div>
          <div style="display:flex;gap:0.65rem;"><button type="submit" class="btn btn-primary" style="flex:1;">Submit Borrowing Request</button><a href="/books/${b.book_id}" class="btn btn-ghost">Cancel</a></div>
        </form>`}
    </div>
  </div>`));
});

app.post('/books/:id/borrow', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (!ctx.student) { addFlash(ctx.sess, 'Please sign in as a student first.', 'warning'); return res.redirect('/student/login'); }
  const out = await dbCall({ action: 'borrow_request', student_id: ctx.student.student_id, book_id: Number(req.params.id), notes: req.body.notes });
  addFlash(ctx.sess, out.message || out.error, out.ok ? 'success' : 'error');
  if (out.ok) return res.redirect('/student/dashboard');
  res.redirect(`/books/${req.params.id}`);
});

app.get('/my-books', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (ctx.student) return res.redirect('/student/dashboard');
  const email = String(req.query.email || '').trim().toLowerCase();
  const d = await dbCall({ action: 'my_books', email });
  const rows = d.requests || [];
  res.send(page(ctx, 'My Books — BookBridge', `
    <section class="page-header"><div class="container"><div class="section-header-row" style="margin-bottom:0;"><div><p class="section-kicker">Track Requests</p><h1>My Books</h1><p>Sign in for the full student dashboard, or look up requests by email.</p></div><a href="/student/login" class="btn btn-primary btn-sm">Student Login</a></div></div></section>
    <section class="section"><div class="container">
      <form method="get" action="/my-books" class="form-panel" style="max-width:680px;margin-bottom:2rem;padding:1.4rem 1.5rem;">
        <label for="myBooksEmail" style="display:block;font-weight:600;color:var(--navy);margin-bottom:0.45rem;">Student Email Address</label>
        <div style="display:flex;gap:0.65rem;flex-wrap:wrap;"><input type="email" id="myBooksEmail" name="email" value="${esc(email)}" placeholder="e.g. ananya.rao@cse.edu" required style="flex:1;min-width:220px;min-height:42px;padding:0.55rem 0.85rem;border:1px solid var(--border-strong);border-radius:var(--radius-sm);"><button type="submit" class="btn btn-primary">Look Up Requests</button></div>
      </form>
      ${email ? (rows.length ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Book</th><th>Shelf</th><th>Requested</th><th>Borrowed</th><th>Due Date</th><th>Returned</th><th>Status</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td class="tabular">#${r.request_id}</td><td><a href="/books/${r.book_id}" style="font-weight:600;color:var(--navy);">${esc(r.title)}</a></td><td class="shelf-code">${esc(r.shelf_location)}</td><td class="tabular">${esc(r.request_date)}</td><td class="tabular">${esc(r.borrow_date || '—')}</td><td class="tabular">${esc(r.due_date || '—')}</td><td class="tabular">${esc(r.return_date || '—')}</td><td><span class="status-text status-${esc(r.status.toLowerCase())}">${esc(r.status)}</span></td></tr>`).join('')}
      </tbody></table></div>` : `<div class="empty-state"><h3>No requests found</h3><p>No records for ${esc(email)}.</p></div>`) : `<div class="empty-state" style="text-align:left;max-width:680px;"><h3>Full Student Dashboard Available</h3><p style="margin-left:0;">Register or sign in to submit requests and track approvals. To preview seeded records, look up <span class="tabular">ananya.rao@cse.edu</span> or <span class="tabular">karthik.menon@cse.edu</span>.</p><a href="/student/register" class="btn btn-secondary btn-sm">Register Student Account</a></div>`}
    </div></section>`));
});

app.get('/about', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const { stats } = await dbCall({ action: 'about' });
  const info = ctx.info;
  res.send(page(ctx, 'About — BookBridge', `
    <section class="page-header"><div class="container"><p class="section-kicker">About BookBridge</p><h1>Connecting CSE Students to the Physical College Library</h1><p>Reserve textbooks online, then collect and return physical copies at the library counter.</p></div></section>
    <section class="section"><div class="container">
      <div class="collection-banner"><p>${esc(info.banner_text)}</p></div>
      <div class="about-split">
        <div><h2 class="section-heading" style="margin-bottom:0.75rem;">Why BookBridge?</h2><p style="color:var(--ink-muted);margin-bottom:1rem;">BookBridge replaces manual registers with a transaction-safe SQLite inventory connected to the CSE department's physical library desk.</p><a href="/explore" class="btn btn-primary">Explore the Catalog</a></div>
        <div class="kpi-grid" style="grid-template-columns:1fr 1fr;margin-bottom:0;">
          <div class="kpi-card"><div class="kpi-label">Registered Books</div><div class="kpi-num">${stats.total_books}</div></div>
          <div class="kpi-card"><div class="kpi-label">Physical Copies</div><div class="kpi-num">${stats.total_copies}</div></div>
          <div class="kpi-card"><div class="kpi-label">CSE Categories</div><div class="kpi-num">${stats.total_categories}</div></div>
          <div class="kpi-card"><div class="kpi-label">Registered Students</div><div class="kpi-num">${stats.total_students}</div></div>
        </div>
      </div>
      <div class="collection-cards" style="margin-top:2.5rem;">
        <div class="collection-card"><h3>Opening Hours</h3><p>${esc(info.opening_hours)}</p><p style="margin-top:0.4rem;">${esc(info.counter_location)}</p></div>
        <div class="collection-card"><h3>Collection Instructions</h3><p>${esc(info.collection_instructions)}</p></div>
        <div class="collection-card"><h3>Return Instructions</h3><p>${esc(info.return_instructions)}</p></div>
      </div>
    </div></section>`));
});

// ---------------------------------------------------------------------------
// Student Module
// ---------------------------------------------------------------------------

app.get('/student/register', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (ctx.student) return res.redirect('/student/dashboard');
  const nxt = String(req.query.next || '');
  res.send(page(ctx, 'Student Registration — BookBridge', `<div class="form-wrap" style="max-width:540px;"><div class="form-panel">
    <p class="section-kicker">Student Portal</p><h1 style="font-size:1.65rem;">Register Student Account</h1><p class="form-lead">Reserve CSE books online and collect them physically from the college library counter.</p>
    <form method="post" action="/student/register${nxt ? `?next=${encodeURIComponent(nxt)}` : ''}"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
      <div class="form-group"><label>Full Name</label><input name="full_name" required></div>
      <div class="form-grid"><div class="form-group"><label>College Email</label><input type="email" name="email" required></div><div class="form-group"><label>USN / Roll Number</label><input name="usn" placeholder="1RV22CS045" required></div></div>
      <div class="form-grid"><div class="form-group"><label>Department</label><input name="department" value="CSE"></div><div class="form-group"><label>Semester</label><select name="semester">${['1st Sem','2nd Sem','3rd Sem','4th Sem','5th Sem','6th Sem','7th Sem','8th Sem'].map((s) => `<option>${s}</option>`).join('')}</select></div></div>
      <div class="form-grid"><div class="form-group"><label>Password</label><input type="password" name="password" minlength="8" required></div><div class="form-group"><label>Confirm Password</label><input type="password" name="confirm_password" minlength="8" required></div></div>
      <button type="submit" class="btn btn-primary btn-block">Create Student Account</button>
    </form>
    <div style="margin-top:1.25rem;padding-top:1rem;border-top:1px solid var(--border);text-align:center;font-size:0.88rem;">Already registered? <a href="/student/login${nxt ? `?next=${encodeURIComponent(nxt)}` : ''}" class="text-link">Sign in</a></div>
  </div></div>`));
});

app.post('/student/register', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const out = await dbCall({ action: 'student_register', ...req.body });
  if (!out.ok) { addFlash(ctx.sess, out.error, 'error'); return res.redirect('/student/register'); }
  ctx.sess.student_id = out.student_id;
  ctx.sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(ctx.sess, `Welcome to BookBridge, ${out.full_name}!`, 'success');
  res.redirect(safeNext(req.query.next, '/student/dashboard'));
});

app.get('/student/login', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (ctx.student) return res.redirect('/student/dashboard');
  const nxt = String(req.query.next || '');
  res.send(page(ctx, 'Student Login — BookBridge', `<div class="form-wrap" style="max-width:460px;"><div class="form-panel">
    <p class="section-kicker">Student Portal</p><h1 style="font-size:1.65rem;">Student Sign In</h1><p class="form-lead">Sign in to request physical books, track approvals, and check return due dates.</p>
    <form method="post" action="/student/login${nxt ? `?next=${encodeURIComponent(nxt)}` : ''}"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
      <div class="form-group"><label>College Email or USN</label><input name="email" placeholder="ananya.rao@cse.edu" required></div>
      <div class="form-group"><label>Password</label><input type="password" name="password" required></div>
      <button type="submit" class="btn btn-primary btn-block">Sign In as Student</button>
    </form>
    <div style="margin-top:1.25rem;padding-top:1rem;border-top:1px solid var(--border);text-align:center;font-size:0.88rem;">New student? <a href="/student/register${nxt ? `?next=${encodeURIComponent(nxt)}` : ''}" class="text-link">Create a student account</a></div>
  </div></div>`));
});

app.post('/student/login', async (req, res) => {
  const ctx = await loadCtx(req, res);
  const out = await dbCall({ action: 'student_login', email: req.body.email, password: req.body.password });
  if (!out.ok) { addFlash(ctx.sess, out.error, 'error'); return res.redirect('/student/login'); }
  ctx.sess.student_id = out.student.student_id;
  ctx.sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(ctx.sess, `Welcome back, ${out.student.full_name}.`, 'success');
  res.redirect(safeNext(req.query.next, '/student/dashboard'));
});

app.post('/student/logout', (req, res) => {
  const { sess } = getSession(req, res);
  sess.student_id = null;
  sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(sess, 'Signed out of your student account.', 'success');
  res.redirect('/');
});

app.get('/student/dashboard', async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (!ctx.student) { addFlash(ctx.sess, 'Please sign in as a student.', 'warning'); return res.redirect('/student/login?next=/student/dashboard'); }
  const d = await dbCall({ action: 'student_dashboard', student_id: ctx.student.student_id });
  const all = d.requests || [];
  const pending = all.filter((r) => r.status === 'Pending');
  const approved = all.filter((r) => r.status === 'Approved');
  const borrowed = all.filter((r) => r.status === 'Borrowed' || r.status === 'Overdue');
  const history = all.filter((r) => r.status === 'Returned' || r.status === 'Rejected');
  const s = ctx.student;
  res.send(page(ctx, 'Student Dashboard — BookBridge', `
    <section class="page-header"><div class="container"><div class="section-header-row" style="margin-bottom:0;"><div><p class="section-kicker">Student Dashboard</p><h1>Welcome, ${esc(s.full_name)}</h1><p class="tabular">${esc(s.usn)} · ${esc(s.email)} · ${esc(s.department)} (${esc(s.semester)})</p></div><a href="/explore" class="btn btn-primary btn-sm">Explore &amp; Request Books</a></div></div></section>
    <section class="section"><div class="container">
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-label">Pending Requests</div><div class="kpi-num">${pending.length}</div></div>
        <div class="kpi-card"><div class="kpi-label">Approved (Ready to Collect)</div><div class="kpi-num">${approved.length}</div></div>
        <div class="kpi-card"><div class="kpi-label">Currently Borrowed</div><div class="kpi-num">${borrowed.length}</div></div>
        <div class="kpi-card"><div class="kpi-label">Borrowing History</div><div class="kpi-num">${history.length}</div></div>
      </div>
      <div class="notice-bar"><strong>Physical Collection Reminder:</strong> Once marked <strong>Approved</strong>, visit <strong>${esc(ctx.info.counter_location)}</strong> (${esc(ctx.info.opening_hours)}) with your College ID card.</div>
      <h2 class="section-heading" style="font-size:1.35rem;margin:1.75rem 0 0.75rem;">Approved — Ready to Collect at Library Counter</h2>
      <div class="table-scroll" style="margin-bottom:2rem;"><table class="data-table"><thead><tr><th>Req ID</th><th>Book</th><th>Shelf</th><th>Approved Date</th><th>Status</th><th>Librarian Note</th></tr></thead><tbody>
        ${approved.length ? approved.map((r) => `<tr><td class="tabular">#${r.request_id}</td><td><a href="/books/${r.book_id}" style="font-weight:600;color:var(--navy);">${esc(r.title)}</a></td><td class="shelf-code">${esc(r.shelf_location)}</td><td class="tabular">${esc(r.approved_date || '—')}</td><td><span class="status-text status-approved">Approved</span></td><td>${esc(r.librarian_notes || 'Bring your College ID.')}</td></tr>`).join('') : '<tr><td colspan="6" style="text-align:center;padding:1.4rem;color:var(--ink-muted);">No approved requests waiting for pickup.</td></tr>'}
      </tbody></table></div>
      <h2 class="section-heading" style="font-size:1.35rem;margin:1.75rem 0 0.75rem;">Currently Borrowed Books &amp; Return Dates</h2>
      <div class="table-scroll" style="margin-bottom:2rem;"><table class="data-table"><thead><tr><th>Req ID</th><th>Book</th><th>Shelf</th><th>Borrowed</th><th>Return Due</th><th>Status</th></tr></thead><tbody>
        ${borrowed.length ? borrowed.map((r) => `<tr><td class="tabular">#${r.request_id}</td><td><a href="/books/${r.book_id}" style="font-weight:600;color:var(--navy);">${esc(r.title)}</a></td><td class="shelf-code">${esc(r.shelf_location)}</td><td class="tabular">${esc(r.borrow_date || '—')}</td><td class="tabular" style="${r.status === 'Overdue' ? 'color:var(--status-err);font-weight:700;' : ''}">${esc(r.due_date || '—')}</td><td><span class="status-text status-${esc(r.status.toLowerCase())}">${esc(r.status)}</span></td></tr>`).join('') : '<tr><td colspan="6" style="text-align:center;padding:1.4rem;color:var(--ink-muted);">No physical books currently checked out.</td></tr>'}
      </tbody></table></div>
      <h2 class="section-heading" style="font-size:1.35rem;margin:1.75rem 0 0.75rem;">Pending Borrowing Requests</h2>
      <div class="table-scroll" style="margin-bottom:2rem;"><table class="data-table"><thead><tr><th>Req ID</th><th>Book</th><th>Requested</th><th>Available Copies</th><th>Status</th><th>Your Note</th></tr></thead><tbody>
        ${pending.length ? pending.map((r) => `<tr><td class="tabular">#${r.request_id}</td><td><a href="/books/${r.book_id}" style="font-weight:600;color:var(--navy);">${esc(r.title)}</a></td><td class="tabular">${esc(r.request_date)}</td><td class="tabular">${r.available_copies}/${r.total_copies}</td><td><span class="status-text status-pending">Pending</span></td><td>${esc(r.notes || '—')}</td></tr>`).join('') : '<tr><td colspan="6" style="text-align:center;padding:1.4rem;color:var(--ink-muted);">No pending requests.</td></tr>'}
      </tbody></table></div>
      <h2 class="section-heading" style="font-size:1.35rem;margin:1.75rem 0 0.75rem;">Borrowing History</h2>
      <div class="table-scroll"><table class="data-table"><thead><tr><th>Req ID</th><th>Book</th><th>Requested</th><th>Borrowed</th><th>Returned</th><th>Status</th></tr></thead><tbody>
        ${history.length ? history.map((r) => `<tr><td class="tabular">#${r.request_id}</td><td><a href="/books/${r.book_id}" style="font-weight:600;color:var(--navy);">${esc(r.title)}</a></td><td class="tabular">${esc(r.request_date)}</td><td class="tabular">${esc(r.borrow_date || '—')}</td><td class="tabular">${esc(r.return_date || '—')}</td><td><span class="status-text status-${esc(r.status.toLowerCase())}">${esc(r.status)}</span></td></tr>`).join('') : '<tr><td colspan="6" style="text-align:center;padding:1.4rem;color:var(--ink-muted);">No past history yet.</td></tr>'}
      </tbody></table></div>
    </div></section>`));
});

// ---------------------------------------------------------------------------
// Librarian Module (with /admin aliases)
// ---------------------------------------------------------------------------

app.get(['/librarian/login', '/admin/login'], async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (ctx.librarian) return res.redirect('/librarian');
  res.send(page(ctx, 'Librarian Login — BookBridge', `<div class="form-wrap" style="max-width:460px;"><div class="form-panel">
    <p class="section-kicker">College Library Desk</p><h1 style="font-size:1.65rem;">Librarian Sign In</h1><p class="form-lead">Manage physical inventory, approve requests, confirm handovers, and log returns.</p>
    <form method="post" action="/librarian/login"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
      <div class="form-group"><label>Librarian Email</label><input type="email" name="email" required></div>
      <div class="form-group"><label>Password</label><input type="password" name="password" required></div>
      <button type="submit" class="btn btn-primary btn-block">Sign In as Librarian</button>
    </form>
    ${!ctx.hasLibrarian ? '<div style="margin-top:1.25rem;padding-top:1rem;border-top:1px solid var(--border);text-align:center;font-size:0.88rem;">First-time setup? <a href="/librarian/setup" class="text-link">Create Librarian Account</a></div>' : ''}
  </div></div>`));
});

app.post(['/librarian/login', '/admin/login'], async (req, res) => {
  const ctx = await loadCtx(req, res);
  const out = await dbCall({ action: 'librarian_login', email: req.body.email, password: req.body.password });
  if (!out.ok) { addFlash(ctx.sess, out.error, 'error'); return res.redirect('/librarian/login'); }
  ctx.sess.librarian_id = out.librarian.librarian_id;
  ctx.sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(ctx.sess, `Signed in as Librarian ${out.librarian.full_name}.`, 'success');
  res.redirect('/librarian');
});

app.get(['/librarian/setup', '/admin/setup'], async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (ctx.hasLibrarian) return res.redirect('/librarian/login');
  res.send(page(ctx, 'Librarian Setup — BookBridge', `<div class="form-wrap" style="max-width:500px;"><div class="form-panel">
    <p class="section-kicker">One-Time Setup</p><h1 style="font-size:1.65rem;">Create Librarian Account</h1><p class="form-lead">This page locks permanently once saved.</p>
    <form method="post" action="/librarian/setup"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
      <div class="form-grid"><div class="form-group"><label>Full Name</label><input name="full_name" required></div><div class="form-group"><label>Staff ID</label><input name="staff_id" value="LIB-01" required></div></div>
      <div class="form-group"><label>Librarian Email</label><input type="email" name="email" required></div>
      <div class="form-grid"><div class="form-group"><label>Password</label><input type="password" name="password" minlength="8" required></div><div class="form-group"><label>Confirm Password</label><input type="password" name="confirm_password" minlength="8" required></div></div>
      <button type="submit" class="btn btn-primary btn-block">Create Librarian Account</button>
    </form>
  </div></div>`));
});

app.post(['/librarian/setup', '/admin/setup'], async (req, res) => {
  const ctx = await loadCtx(req, res);
  const out = await dbCall({ action: 'librarian_setup', ...req.body });
  if (!out.ok) { addFlash(ctx.sess, out.error, 'error'); return res.redirect('/librarian/setup'); }
  ctx.sess.librarian_id = out.librarian_id;
  ctx.sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(ctx.sess, 'Librarian account created.', 'success');
  res.redirect('/librarian');
});

app.post(['/librarian/logout', '/admin/logout'], (req, res) => {
  const { sess } = getSession(req, res);
  sess.librarian_id = null;
  sess.csrf = crypto.randomBytes(24).toString('hex');
  addFlash(sess, 'Signed out of the Librarian Console.', 'success');
  res.redirect('/');
});

app.get(['/librarian', '/admin'], async (req, res) => {
  const ctx = await loadCtx(req, res);
  if (!ctx.librarian) { addFlash(ctx.sess, 'Please sign in as a librarian.', 'warning'); return res.redirect('/librarian/login'); }
  const tab = String(req.query.tab || 'requests');
  const stFilter = String(req.query.status || '');
  const d = await dbCall({ action: 'librarian_data', edit_book: req.query.edit_book || 0, status_filter: stFilter });
  const eb = d.edit_book;
  const info = d.library_info;
  let bodyTab = '';

  if (tab === 'requests') {
    bodyTab = `<div class="status-filter-row"><a href="/librarian?tab=requests" class="${!stFilter ? 'active' : ''}">All</a>${['Pending','Approved','Borrowed','Overdue','Returned','Rejected'].map((s) => `<a href="/librarian?tab=requests&status=${s}" class="${stFilter === s ? 'active' : ''}">${s}</a>`).join('')}</div>
      <div class="table-scroll"><table class="data-table"><thead><tr><th>ID</th><th>Student</th><th>Book &amp; Shelf</th><th>Copies (A/R/B/T)</th><th>Dates</th><th>Status</th><th>Librarian Desk Action</th></tr></thead><tbody>
      ${d.requests.map((r) => `<tr><td class="tabular">#${r.request_id}</td>
        <td><strong>${esc(r.student_name)}</strong><div class="tabular" style="font-size:0.78rem;color:var(--navy);">${esc(r.usn)}</div><div style="font-size:0.75rem;color:var(--ink-muted);">${esc(r.student_email)}</div></td>
        <td><strong>${esc(r.title)}</strong><div class="shelf-code">Shelf ${esc(r.shelf_location)}</div>${r.notes ? `<div style="font-size:0.75rem;color:var(--ink-muted);">Note: ${esc(r.notes)}</div>` : ''}</td>
        <td class="tabular">${r.available_copies}/${r.reserved_copies}/${r.borrowed_copies}/${r.total_copies}</td>
        <td class="tabular" style="font-size:0.78rem;"><div>Req: ${esc(r.request_date)}</div>${r.borrow_date ? `<div>Out: ${esc(r.borrow_date)}</div>` : ''}${r.due_date ? `<div style="${r.status === 'Overdue' ? 'color:var(--status-err);font-weight:700;' : ''}">Due: ${esc(r.due_date)}</div>` : ''}${r.return_date ? `<div>Ret: ${esc(r.return_date)}</div>` : ''}</td>
        <td><span class="status-text status-${esc(r.status.toLowerCase())}">${esc(r.status)}</span></td>
        <td>${r.status === 'Pending'
          ? `<div class="desk-action-box"><form method="post" action="/librarian/requests/${r.request_id}/status"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="hidden" name="action" value="approve"><input type="text" name="librarian_notes" class="desk-note-input" placeholder="Pickup note" style="margin-bottom:0.35rem;"><button class="btn btn-primary btn-sm" ${r.available_copies <= 0 ? 'disabled' : ''}>Approve &amp; Reserve</button></form><form method="post" action="/librarian/requests/${r.request_id}/status"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="hidden" name="action" value="reject"><button class="btn btn-danger btn-sm">Reject</button></form></div>`
          : r.status === 'Approved'
            ? `<div class="desk-action-box"><form method="post" action="/librarian/requests/${r.request_id}/status"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="hidden" name="action" value="handover"><div class="desk-inline-fields" style="margin-bottom:0.3rem;"><div><label>Borrow Date</label><input type="date" name="borrow_date" value="${d.today_iso}" required></div><div><label>Return Due</label><input type="date" name="due_date" value="${d.default_due}" required></div></div><label class="desk-check-label" style="margin-bottom:0.3rem;"><input type="checkbox" required> Student ID verified at counter</label><button class="btn btn-primary btn-sm">Confirm Handover</button></form><form method="post" action="/librarian/requests/${r.request_id}/status"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="hidden" name="action" value="reject"><button class="btn btn-ghost btn-sm">Cancel Hold</button></form></div>`
            : (r.status === 'Borrowed' || r.status === 'Overdue')
              ? `<div class="desk-action-box"><form method="post" action="/librarian/requests/${r.request_id}/status"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="hidden" name="action" value="return"><input type="date" name="return_date" value="${d.today_iso}" class="desk-note-input" style="margin-bottom:0.3rem;" required><input type="text" name="librarian_notes" class="desk-note-input" placeholder="Condition note" style="margin-bottom:0.3rem;"><button class="btn btn-secondary btn-sm">Mark Returned</button></form></div>`
              : `<span style="font-size:0.8rem;color:var(--ink-light);">${esc(r.librarian_notes || 'Closed')}</span>`}</td></tr>`).join('')}
      </tbody></table></div>`;
  } else if (tab === 'books') {
    bodyTab = `<div class="admin-books-layout">
      <div class="form-panel"><h2 style="font-size:1.25rem;">${eb ? 'Edit Book &amp; Inventory' : 'Add New Physical Book'}</h2>
        <form method="post" action="${eb ? `/librarian/books/${eb.book_id}/edit` : '/librarian/books/add'}" style="margin-top:1rem;"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
          <div class="form-group"><label>Book Title</label><input name="title" value="${esc(eb?.title || '')}" required></div>
          <div class="form-group"><label>Author</label><input name="author" value="${esc(eb?.author || '')}" required></div>
          <div class="form-group"><label>Category</label><select name="category">${CATEGORIES.map((c) => `<option ${eb?.category === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></div>
          <div class="form-grid"><div class="form-group"><label>Total Copies</label><input type="number" name="total_copies" min="0" value="${eb ? eb.total_copies : 3}" required></div><div class="form-group"><label>Shelf Location</label><input name="shelf_location" value="${esc(eb?.shelf_location || 'CSE-A1')}" required></div></div>
          <div class="form-grid"><div class="form-group"><label>Publisher</label><input name="publisher" value="${esc(eb?.publisher || '')}"></div><div class="form-group"><label>Year</label><input type="number" name="publication_year" value="${esc(eb?.publication_year || '')}"></div></div>
          <div class="form-group"><label>ISBN</label><input name="isbn" value="${esc(eb?.isbn || '')}"></div>
          <div class="form-group"><label>Description</label><textarea name="description" required>${esc(eb?.description || '')}</textarea></div>
          <button type="submit" class="btn btn-primary">${eb ? 'Save Changes' : 'Add Book'}</button> ${eb ? '<a href="/librarian?tab=books" class="btn btn-ghost">Cancel</a>' : ''}
        </form>
      </div>
      <div class="table-scroll"><table class="data-table"><thead><tr><th>Title &amp; Author</th><th>A / R / B</th><th>Qty &amp; Shelf Update</th><th>Actions</th></tr></thead><tbody>
        ${d.books.map((b) => `<tr><td><strong>${esc(b.title)}</strong><div style="font-size:0.78rem;color:var(--ink-muted);">${esc(b.author)} · ${esc(b.category)}</div></td>
          <td class="tabular"><strong style="color:${b.available_copies > 0 ? 'var(--status-ok)' : 'var(--status-err)'};">${b.available_copies}</strong> / ${b.reserved_copies} / ${b.borrowed_copies}</td>
          <td><form method="post" action="/librarian/books/${b.book_id}/inventory" style="display:flex;gap:0.35rem;align-items:center;"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><input type="number" name="total_copies" value="${b.total_copies}" min="${b.reserved_copies + b.borrowed_copies}" style="width:58px;min-height:32px;padding:0.2rem;border:1px solid var(--border-strong);border-radius:4px;"><input type="text" name="shelf_location" value="${esc(b.shelf_location)}" style="width:104px;min-height:32px;padding:0.2rem;border:1px solid var(--border-strong);border-radius:4px;font-family:var(--font-mono);font-size:0.78rem;"><button class="btn btn-ghost btn-sm" style="min-height:32px;">Save</button></form></td>
          <td><div class="table-actions"><a href="/librarian?tab=books&edit_book=${b.book_id}" class="btn btn-secondary btn-sm">Edit</a><form method="post" action="/librarian/books/${b.book_id}/delete" data-confirm="Delete '${esc(b.title)}'?"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}"><button class="btn btn-danger btn-sm">Delete</button></form></div></td></tr>`).join('')}
      </tbody></table></div>
    </div>`;
  } else if (tab === 'history') {
    bodyTab = `<div class="table-scroll"><table class="data-table"><thead><tr><th>Tx ID</th><th>Action</th><th>Book</th><th>Student</th><th>Borrow / Due / Return</th><th>Handled By</th><th>Notes</th></tr></thead><tbody>
      ${d.transactions.map((t) => `<tr><td class="tabular">#${t.transaction_id}</td><td><strong>${esc(t.action_type)}</strong><div class="tabular" style="font-size:0.74rem;color:var(--ink-light);">${esc((t.created_at || '').slice(0, 16))}</div></td><td><strong>${esc(t.title)}</strong><div class="shelf-code">${esc(t.shelf_location)}</div></td><td>${esc(t.student_name || '—')}${t.student_usn ? `<div class="tabular" style="font-size:0.75rem;color:var(--ink-muted);">${esc(t.student_usn)}</div>` : ''}</td><td class="tabular" style="font-size:0.78rem;">${t.borrow_date ? `Out: ${esc(t.borrow_date)}<br>` : ''}${t.due_date ? `Due: ${esc(t.due_date)}<br>` : ''}${t.return_date ? `Ret: ${esc(t.return_date)}` : ''}${!t.borrow_date && !t.due_date && !t.return_date ? '—' : ''}</td><td>${esc(t.librarian_name || 'System / Student')}</td><td style="font-size:0.8rem;color:var(--ink-muted);">${esc(t.notes)}</td></tr>`).join('')}
    </tbody></table></div>`;
  } else if (tab === 'students') {
    bodyTab = `<div class="table-scroll"><table class="data-table"><thead><tr><th>Student Name</th><th>USN</th><th>Email</th><th>Dept / Sem</th><th>Requests</th><th>Active Loans</th></tr></thead><tbody>
      ${d.students.map((s) => `<tr><td><strong>${esc(s.full_name)}</strong></td><td class="tabular">${esc(s.usn)}</td><td>${esc(s.email)}</td><td>${esc(s.department)} · ${esc(s.semester)}</td><td class="tabular">${s.request_count}</td><td class="tabular">${s.active_loans}</td></tr>`).join('')}
    </tbody></table></div>`;
  } else {
    bodyTab = `<div class="form-panel" style="max-width:760px;"><h2 style="font-size:1.25rem;">Library Collection &amp; Counter Information</h2><p class="form-lead" style="margin-bottom:1.25rem;">Edits appear immediately across the Homepage, About page, Book Details, and Student Dashboard.</p>
      <form method="post" action="/librarian/settings"><input type="hidden" name="csrf_token" value="${esc(ctx.sess.csrf)}">
        <div class="form-group"><label>Library Connection Notice</label><textarea name="banner_text" required>${esc(info.banner_text)}</textarea></div>
        <div class="form-grid"><div class="form-group"><label>Designated Counter / Location</label><input name="counter_location" value="${esc(info.counter_location)}" required></div><div class="form-group"><label>Opening Hours</label><input name="opening_hours" value="${esc(info.opening_hours)}" required></div></div>
        <div class="form-grid"><div class="form-group"><label>Desk Email</label><input type="email" name="contact_email" value="${esc(info.contact_email)}" required></div><div class="form-group"><label>Standard Loan Days</label><input type="number" name="loan_duration_days" min="1" max="90" value="${esc(info.loan_duration_days)}" required></div></div>
        <div class="form-group"><label>Collection Instructions</label><textarea name="collection_instructions" required>${esc(info.collection_instructions)}</textarea></div>
        <div class="form-group"><label>Return Instructions</label><textarea name="return_instructions" required>${esc(info.return_instructions)}</textarea></div>
        <button type="submit" class="btn btn-primary">Save Library Collection Information</button>
      </form></div>`;
  }

  const st = d.stats;
  res.send(page(ctx, 'Librarian Console — BookBridge', `<section class="page-header"><div class="container"><p class="section-kicker">Librarian Console · ${esc(ctx.librarian.staff_id)}</p><h1>College Library Management</h1><p>Signed in as ${esc(ctx.librarian.full_name)} (${esc(ctx.librarian.email)})</p></div></section>
    <section class="section"><div class="container">
      <div class="kpi-grid-5">
        <div class="kpi-card"><div class="kpi-label">Registered Books</div><div class="kpi-num">${st.total_books}</div></div>
        <div class="kpi-card"><div class="kpi-label">Available Copies</div><div class="kpi-num">${st.available_copies}</div></div>
        <div class="kpi-card"><div class="kpi-label">Borrowed Copies</div><div class="kpi-num">${st.borrowed_copies}</div></div>
        <div class="kpi-card"><div class="kpi-label">Pending Requests</div><div class="kpi-num">${st.pending_requests}</div></div>
        <div class="kpi-card"><div class="kpi-label">Overdue Books</div><div class="kpi-num" style="color:${st.overdue_books > 0 ? 'var(--status-err)' : 'var(--navy)'};">${st.overdue_books}</div></div>
      </div>
      <nav class="admin-tabs">
        <a href="/librarian?tab=requests" class="admin-tab ${tab === 'requests' ? 'active' : ''}">Borrow Requests (${d.requests.length})</a>
        <a href="/librarian?tab=books" class="admin-tab ${tab === 'books' ? 'active' : ''}">Inventory &amp; Books (${d.books.length})</a>
        <a href="/librarian?tab=history" class="admin-tab ${tab === 'history' ? 'active' : ''}">Transaction History</a>
        <a href="/librarian?tab=students" class="admin-tab ${tab === 'students' ? 'active' : ''}">Students (${d.students.length})</a>
        <a href="/librarian?tab=settings" class="admin-tab ${tab === 'settings' ? 'active' : ''}">Collection Info</a>
      </nav>
      ${bodyTab}
    </div></section>`));
});

app.post(['/librarian/books/add', '/admin/books/add'], async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_add_book', librarian_id: ctx.librarian.librarian_id, ...req.body }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=books'); });
app.post(['/librarian/books/:id/edit', '/admin/books/:id/edit'], async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_edit_book', librarian_id: ctx.librarian.librarian_id, book_id: Number(req.params.id), ...req.body }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=books'); });
app.post(['/librarian/books/:id/inventory', '/admin/books/:id/availability'], async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_inventory', librarian_id: ctx.librarian.librarian_id, book_id: Number(req.params.id), total_copies: req.body.total_copies, shelf_location: req.body.shelf_location }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=books'); });
app.post(['/librarian/books/:id/delete', '/admin/books/:id/delete'], async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_delete_book', book_id: Number(req.params.id) }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=books'); });
app.post(['/librarian/requests/:id/status', '/admin/requests/:id/status'], async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_request_status', librarian_id: ctx.librarian.librarian_id, request_id: Number(req.params.id), op: req.body.action, borrow_date: req.body.borrow_date, due_date: req.body.due_date, return_date: req.body.return_date, librarian_notes: req.body.librarian_notes }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=requests'); });
app.post('/librarian/settings', async (req, res) => { const ctx = await loadCtx(req, res); if (!ctx.librarian) return res.status(403).send('Forbidden'); const o = await dbCall({ action: 'librarian_settings', ...req.body }); addFlash(ctx.sess, o.message || o.error, o.ok ? 'success' : 'error'); res.redirect('/librarian?tab=settings'); });

app.use(async (req, res) => {
  const ctx = await loadCtx(req, res);
  res.status(404).send(page(ctx, '404 Not Found', '<section class="section"><div class="container" style="text-align:center;"><h1>Page Not Found</h1><a href="/" class="btn btn-primary" style="margin-top:1rem;">Go Home</a></div></section>'));
});

app.listen(PORT, HOST, () => console.log(`BookBridge CSE College Library preview running at http://${HOST}:${PORT}`));
