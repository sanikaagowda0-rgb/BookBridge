document.addEventListener('DOMContentLoaded', () => {
  // 1. Mobile Navigation Drawer
  const menuBtn = document.getElementById('mobileMenuBtn');
  const mobileDrawer = document.getElementById('mobileDrawer');
  menuBtn?.addEventListener('click', () => {
    const isOpen = mobileDrawer?.classList.toggle('open');
    menuBtn.setAttribute('aria-expanded', String(Boolean(isOpen)));
  });

  // 2. Dismissible Flash Notifications
  document.querySelectorAll('.flash-dismiss').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = btn.closest('.flash-item');
      if (item) {
        item.style.opacity = '0';
        setTimeout(() => item.remove(), 200);
      }
    });
  });

  // 3. Cover Image Preview on Book & Exchange Uploads
  document.querySelectorAll('input[type="file"][data-preview-target]').forEach((input) => {
    input.addEventListener('change', () => {
      const img = document.getElementById(input.dataset.previewTarget || '');
      if (!img || !input.files?.[0]) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        if (typeof ev.target?.result === 'string') {
          img.src = ev.target.result;
          img.hidden = false;
        }
      };
      reader.readAsDataURL(input.files[0]);
    });
  });

  // 4. Inline Confirmation Dialog (replaces window.confirm)
  const confirmModal = document.getElementById('confirmModal');
  const confirmTitle = document.getElementById('confirmModalTitle');
  const confirmMessage = document.getElementById('confirmModalMessage');
  const confirmAccept = document.getElementById('confirmModalAccept');
  const confirmCancel = document.getElementById('confirmModalCancel');
  let pendingForm = null;

  function closeConfirm() {
    confirmModal?.classList.remove('open');
    pendingForm = null;
  }

  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (e) => {
      if (form.dataset.confirmed === 'true') return;
      e.preventDefault();
      pendingForm = form;
      if (confirmTitle) confirmTitle.textContent = form.dataset.confirmTitle || 'Confirm Action';
      if (confirmMessage) confirmMessage.textContent = form.dataset.confirm || 'Are you sure?';
      confirmModal?.classList.add('open');
    });
  });

  confirmAccept?.addEventListener('click', () => {
    if (pendingForm) {
      pendingForm.dataset.confirmed = 'true';
      pendingForm.submit();
    }
    closeConfirm();
  });
  confirmCancel?.addEventListener('click', closeConfirm);
  confirmModal?.addEventListener('click', (e) => { if (e.target === confirmModal) closeConfirm(); });

  // 4b. Access Restricted Popup Modal (@cambridge.edu.in enforcement)
  const accessModal = document.getElementById('accessRestrictedModal');
  const accessClose = document.getElementById('accessModalClose');
  function closeAccessModal() {
    accessModal?.classList.remove('open', 'is-open');
  }
  accessClose?.addEventListener('click', closeAccessModal);
  accessModal?.addEventListener('click', (e) => { if (e.target === accessModal) closeAccessModal(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeConfirm();
      closeAccessModal();
    }
  });

  // 4c. Live New Return Date Preview for Extension Requests
  function updateExtensionPreview(selectEl) {
    const targetId = selectEl.dataset.previewTarget || '';
    const previewEl = targetId ? document.getElementById(targetId) : null;
    const baseStr = (selectEl.dataset.currentDue || '').slice(0, 10);
    const days = parseInt(selectEl.value, 10);
    if (!previewEl || !baseStr || Number.isNaN(days)) return;
    const parts = baseStr.split('-').map(Number);
    if (parts.length !== 3) return;
    const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    dt.setUTCDate(dt.getUTCDate() + days);
    const y = dt.getUTCFullYear();
    const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
    const d = String(dt.getUTCDate()).padStart(2, '0');
    previewEl.textContent = `${y}-${m}-${d}`;
  }
  document.querySelectorAll('.ext-days-select').forEach((sel) => {
    updateExtensionPreview(sel);
    sel.addEventListener('change', () => updateExtensionPreview(sel));
  });

  // 5. Live Search, Filter & Sort on /explore (SQLite /api/books)
  const form = document.getElementById('exploreFilterForm');
  const searchInput = document.getElementById('exploreSearchInput');
  const clearBtn = document.getElementById('exploreSearchClear');
  const catSelect = document.getElementById('exploreCategorySelect');
  const availSelect = document.getElementById('exploreAvailabilitySelect');
  const sortSelect = document.getElementById('exploreSortSelect');
  const grid = document.getElementById('exploreBooksGrid');
  const countEl = document.getElementById('exploreResultsCount');
  const emptyEl = document.getElementById('exploreEmptyState');

  function make(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function renderCard(book) {
    const card = make('article', 'book-card');
    const coverLink = document.createElement('a');
    coverLink.className = 'book-cover-frame';
    coverLink.href = book.detail_url;

    if (book.cover_url) {
      const img = document.createElement('img');
      img.src = book.cover_url;
      img.alt = `${book.title} cover`;
      img.loading = 'lazy';
      img.referrerPolicy = 'no-referrer';
      coverLink.appendChild(img);
    } else {
      const cloth = make('div', 'book-cover-cloth');
      cloth.style.backgroundColor = book.palette_bg || '#1B4332';
      cloth.style.color = book.palette_ink || '#F4EFE2';
      cloth.appendChild(make('span', 'cloth-spine'));
      cloth.appendChild(make('span', 'cloth-cat', book.category));
      cloth.appendChild(make('span', 'cloth-title', book.title));
      cloth.appendChild(make('span', 'cloth-author', book.author));
      coverLink.appendChild(cloth);
    }

    const body = make('div', 'book-card-body');
    const meta = make('div', 'book-meta-line');
    meta.appendChild(make('span', '', `#${book.book_id}`));
    const sep = make('span', '', '·');
    sep.setAttribute('aria-hidden', 'true');
    meta.appendChild(sep);
    const slug = String(book.availability_status || 'available').toLowerCase().replaceAll(' ', '-');
    meta.appendChild(make('span', `status-text status-${slug}`, book.availability_status));

    const title = make('h3', 'book-card-title');
    const titleLink = make('a', '', book.title);
    titleLink.href = book.detail_url;
    title.appendChild(titleLink);

    const author = make('p', 'book-card-author', book.author);

    const availCopies = Number(book.available_copies ?? 0);
    const totalCopies = Number(book.total_copies ?? availCopies);
    const copyMeta = make('div', 'copy-meta-line');
    copyMeta.appendChild(make('span', 'tabular', `${availCopies}/${totalCopies} copies available`));

    const actions = make('div', 'book-card-actions');
    const viewBtn = make('a', 'btn btn-secondary btn-sm', 'View Details');
    viewBtn.href = book.detail_url;
    actions.appendChild(viewBtn);

    if (availCopies > 0) {
      const borrowBtn = make('a', 'btn btn-primary btn-sm', 'Request Borrow');
      borrowBtn.href = book.detail_url;
      actions.appendChild(borrowBtn);
    } else {
      const disabledBtn = make('span', 'btn btn-ghost btn-sm', 'Unavailable');
      disabledBtn.setAttribute('aria-disabled', 'true');
      actions.appendChild(disabledBtn);
    }

    body.appendChild(meta);
    body.appendChild(title);
    body.appendChild(author);
    body.appendChild(copyMeta);
    body.appendChild(actions);
    card.appendChild(coverLink);
    card.appendChild(body);
    return card;
  }

  let debounce = null;
  async function updateBooks() {
    if (!form || !grid) return;
    const params = new URLSearchParams();
    const q = (searchInput?.value || '').trim();
    const cat = catSelect?.value || '';
    const avail = availSelect?.value || '';
    const sort = sortSelect?.value || 'az';

    if (q) params.set('q', q);
    if (cat) params.set('category', cat);
    if (avail) params.set('availability', avail);
    if (sort) params.set('sort', sort);
    if (clearBtn) clearBtn.hidden = !q;

    const qs = params.toString();
    window.history.replaceState({}, '', qs ? `${window.location.pathname}?${qs}` : window.location.pathname);

    try {
      const res = await fetch(`/api/books?${qs}`);
      if (!res.ok) return;
      const data = await res.json();
      grid.textContent = '';
      if (countEl) {
        countEl.textContent = `${data.count} ${data.count === 1 ? 'textbook' : 'textbooks'} found`;
      }
      if (data.books.length === 0) {
        grid.hidden = true;
        if (emptyEl) emptyEl.hidden = false;
      } else {
        grid.hidden = false;
        if (emptyEl) emptyEl.hidden = true;
        data.books.forEach((b) => grid.appendChild(renderCard(b)));
      }
    } catch (_err) {
      // Fall back to standard form GET submit
    }
  }

  if (form && grid) {
    searchInput?.addEventListener('input', () => {
      clearTimeout(debounce);
      debounce = setTimeout(updateBooks, 160);
    });
    clearBtn?.addEventListener('click', () => {
      if (searchInput) {
        searchInput.value = '';
        searchInput.focus();
      }
      updateBooks();
    });
    catSelect?.addEventListener('change', updateBooks);
    availSelect?.addEventListener('change', updateBooks);
    sortSelect?.addEventListener('change', updateBooks);
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      updateBooks();
    });
    document.getElementById('resetFiltersBtn')?.addEventListener('click', () => {
      if (searchInput) searchInput.value = '';
      if (catSelect) catSelect.value = '';
      if (availSelect) availSelect.value = '';
      if (sortSelect) sortSelect.value = 'az';
      updateBooks();
    });
  }

  // 6. Live Book Search & Quick Selection on /borrow (reuses SQLite /api/books)
  const borrowForm = document.getElementById('borrowRequestForm');
  const borrowSearchInput = document.getElementById('borrowSearchInput');
  const borrowSearchClear = document.getElementById('borrowSearchClear');
  const borrowSearchStatus = document.getElementById('borrowSearchStatus');
  const borrowSearchLoading = document.getElementById('borrowSearchLoading');
  const borrowSearchError = document.getElementById('borrowSearchError');
  const borrowSelect = document.getElementById('borrowBookSelect');
  const borrowResults = document.getElementById('borrowBookResults');
  const borrowSummary = document.getElementById('borrowSelectedSummary');
  const borrowBadge = document.getElementById('borrowCatalogBadge');
  const borrowSubmitBtn = document.getElementById('borrowSubmitBtn');

  if (borrowForm && borrowSelect) {
    let borrowDebounce = null;
    let borrowAbort = null;
    let borrowSubmitting = false;

    // Cache initial server-rendered books so selections and error fallbacks stay accurate
    const knownBooks = new Map();
    Array.from(borrowSelect.options).forEach((opt) => {
      if (!opt.value) return;
      knownBooks.set(String(opt.value), {
        book_id: Number(opt.value),
        title: opt.dataset.title || opt.textContent || '',
        author: opt.dataset.author || '',
        category: opt.dataset.category || '',
        available_copies: Number(opt.dataset.available ?? 0),
        total_copies: Number(opt.dataset.total ?? 0),
      });
    });

    function sortAvailableFirst(list) {
      return [...list].sort((a, b) => {
        const aAvail = Number(a.available_copies ?? 0) > 0 ? 0 : 1;
        const bAvail = Number(b.available_copies ?? 0) > 0 ? 0 : 1;
        if (aAvail !== bAvail) return aAvail - bAvail;
        return String(a.title || '').localeCompare(String(b.title || ''));
      });
    }

    function updateSelectedSummary() {
      const selectedId = String(borrowSelect.value || '');
      if (borrowResults) {
        borrowResults.querySelectorAll('.borrow-book-option').forEach((btn) => {
          const isMatch = btn.dataset.bookId === selectedId && selectedId !== '';
          btn.classList.toggle('is-selected', isMatch);
          btn.setAttribute('aria-selected', String(isMatch));
          const pickLabel = btn.querySelector('.borrow-pick-label');
          if (pickLabel && !btn.disabled) {
            pickLabel.textContent = isMatch ? 'Selected' : 'Select';
          }
        });
      }
      if (!borrowSummary) return;
      const bk = selectedId ? knownBooks.get(selectedId) : null;
      if (!bk) {
        borrowSummary.hidden = true;
        borrowSummary.textContent = '';
        return;
      }
      borrowSummary.hidden = false;
      borrowSummary.textContent = '';
      borrowSummary.appendChild(make('strong', '', `Selected: #${bk.book_id} — ${bk.title}`));
      const extra = ` by ${bk.author} (${bk.available_copies}/${bk.total_copies} available)`;
      borrowSummary.appendChild(document.createTextNode(extra));
    }

    function buildOptionEl(bk, selectedId, preservedNote = false) {
      const opt = document.createElement('option');
      const avail = Number(bk.available_copies ?? 0);
      const total = Number(bk.total_copies ?? avail);
      opt.value = String(bk.book_id);
      opt.dataset.title = bk.title || '';
      opt.dataset.author = bk.author || '';
      opt.dataset.category = bk.category || '';
      opt.dataset.available = String(avail);
      opt.dataset.total = String(total);
      opt.textContent = `#${bk.book_id} — ${bk.title} (${bk.author}) [${avail}/${total} available]${preservedNote ? ' — currently selected' : ''}`;
      if (avail <= 0) opt.disabled = true;
      if (String(bk.book_id) === selectedId) opt.selected = true;
      return opt;
    }

    function renderBorrowBooks(books, query) {
      const sorted = sortAvailableFirst(books);
      const selectedId = String(borrowSelect.value || '');
      sorted.forEach((bk) => knownBooks.set(String(bk.book_id), bk));

      // Rebuild <select> options cleanly while preserving any active selection
      borrowSelect.textContent = '';
      const placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = sorted.length > 0
        ? 'Choose a textbook from the library catalogue'
        : 'No matching textbooks found';
      borrowSelect.appendChild(placeholder);

      const matchedIds = new Set(sorted.map((bk) => String(bk.book_id)));
      if (selectedId && !matchedIds.has(selectedId) && knownBooks.has(selectedId)) {
        borrowSelect.appendChild(buildOptionEl(knownBooks.get(selectedId), selectedId, true));
      }
      sorted.forEach((bk) => {
        borrowSelect.appendChild(buildOptionEl(bk, selectedId));
      });
      borrowSelect.value = selectedId && (matchedIds.has(selectedId) || knownBooks.has(selectedId)) ? selectedId : '';

      // Rebuild clickable quick-pick list
      if (borrowResults) {
        borrowResults.textContent = '';
        if (sorted.length === 0) {
          const empty = make('div', 'borrow-list-empty');
          empty.appendChild(make('strong', '', query ? `No CSE textbooks match "${query}".` : 'No CSE textbooks are currently in the catalogue.'));
          if (query) {
            empty.appendChild(document.createTextNode(' Clear the search box to view all books again.'));
          }
          borrowResults.appendChild(empty);
        } else {
          sorted.forEach((bk) => {
            const avail = Number(bk.available_copies ?? 0);
            const total = Number(bk.total_copies ?? avail);
            const isSelected = String(bk.book_id) === selectedId && selectedId !== '';
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = `borrow-book-option${isSelected ? ' is-selected' : ''}${avail <= 0 ? ' is-unavailable' : ''}`;
            btn.dataset.bookId = String(bk.book_id);
            btn.setAttribute('aria-selected', String(isSelected));
            if (avail <= 0) btn.disabled = true;

            const main = make('span', 'borrow-book-main');
            main.appendChild(make('strong', 'borrow-book-title', bk.title));
            main.appendChild(make('span', 'borrow-book-author', `${bk.author} · ${bk.category} · #${bk.book_id}`));

            const side = make('span', 'borrow-book-side');
            side.appendChild(make(
              'span',
              `status-text ${avail > 0 ? 'status-available' : 'status-unavailable'} tabular`,
              avail > 0 ? `${avail}/${total} available` : 'Unavailable'
            ));
            side.appendChild(make(
              'span',
              'borrow-pick-label',
              isSelected ? 'Selected' : (avail > 0 ? 'Select' : 'Out of stock')
            ));

            btn.appendChild(main);
            btn.appendChild(side);
            borrowResults.appendChild(btn);
          });
        }
      }

      if (borrowSearchStatus) {
        if (query) {
          borrowSearchStatus.textContent = `${sorted.length} matching CSE ${sorted.length === 1 ? 'textbook' : 'textbooks'} for "${query}".`;
        } else {
          borrowSearchStatus.textContent = `Showing ${sorted.length} CSE ${sorted.length === 1 ? 'textbook' : 'textbooks'} from the library catalogue.`;
        }
      }
      if (borrowBadge && !query) {
        borrowBadge.textContent = `${sorted.length} ${sorted.length === 1 ? 'book' : 'books'} in catalogue`;
      }
      updateSelectedSummary();
    }

    async function fetchBorrowBooks() {
      const q = (borrowSearchInput?.value || '').trim();
      if (borrowSearchClear) borrowSearchClear.hidden = !q;
      if (borrowSearchError) {
        borrowSearchError.hidden = true;
        borrowSearchError.textContent = '';
      }
      if (borrowAbort) borrowAbort.abort();
      borrowAbort = new AbortController();
      if (borrowSearchLoading) borrowSearchLoading.hidden = false;

      try {
        const params = new URLSearchParams({ sort: 'az' });
        if (q) params.set('q', q);
        const res = await fetch(`/api/books?${params.toString()}`, {
          headers: { Accept: 'application/json' },
          signal: borrowAbort.signal,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!Array.isArray(data.books)) throw new Error('Invalid catalogue response');
        renderBorrowBooks(data.books, q);
      } catch (err) {
        if (err && err.name === 'AbortError') return;
        if (borrowSearchError) {
          borrowSearchError.textContent = 'Could not load books right now. Please try searching again or choose from the loaded catalogue list.';
          borrowSearchError.hidden = false;
        }
      } finally {
        if (borrowSearchLoading) borrowSearchLoading.hidden = true;
      }
    }

    borrowSearchInput?.addEventListener('input', () => {
      const q = (borrowSearchInput.value || '').trim();
      if (borrowSearchClear) borrowSearchClear.hidden = !q;
      clearTimeout(borrowDebounce);
      borrowDebounce = setTimeout(fetchBorrowBooks, 150);
    });

    borrowSearchInput?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        clearTimeout(borrowDebounce);
        fetchBorrowBooks();
      }
    });

    borrowSearchClear?.addEventListener('click', () => {
      if (borrowSearchInput) {
        borrowSearchInput.value = '';
        borrowSearchInput.focus();
      }
      borrowSearchClear.hidden = true;
      clearTimeout(borrowDebounce);
      fetchBorrowBooks();
    });

    borrowResults?.addEventListener('click', (e) => {
      const btn = e.target.closest('.borrow-book-option');
      if (!btn || btn.disabled) return;
      const id = btn.dataset.bookId || '';
      if (!id) return;
      borrowSelect.value = id;
      updateSelectedSummary();
      borrowSelect.focus({ preventScroll: true });
    });

    borrowSelect.addEventListener('change', updateSelectedSummary);

    borrowForm.addEventListener('submit', (e) => {
      if (borrowSubmitting) {
        e.preventDefault();
        return;
      }
      const chosenId = String(borrowSelect.value || '').trim();
      const chosenBook = chosenId ? knownBooks.get(chosenId) : null;
      if (!chosenId || !chosenBook || Number(chosenBook.available_copies ?? 0) <= 0) {
        e.preventDefault();
        if (borrowSearchError) {
          borrowSearchError.textContent = 'Please select an available CSE textbook before submitting your request.';
          borrowSearchError.hidden = false;
        }
        borrowSelect.focus();
        return;
      }
      borrowSubmitting = true;
      if (borrowSubmitBtn) {
        borrowSubmitBtn.disabled = true;
        borrowSubmitBtn.textContent = 'Submitting Request…';
      }
    });

    updateSelectedSummary();
  }
});
