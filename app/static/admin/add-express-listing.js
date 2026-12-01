(function () {
  'use strict';

  const form = document.getElementById('expressForm');
  if (!form) return;

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const MAX_IMAGES = 12;
  const uploadUrl = form.dataset.uploadUrl || '';
  const uploadVideoUrl = form.dataset.uploadVideoUrl || '';
  const uploadDocumentUrl = form.dataset.uploadDocumentUrl || '';
  const csrfToken = () =>
    $('input[name="csrf_token"]', form)?.value ||
    document.querySelector('meta[name="csrf-token"]')?.content ||
    '';

  /** @type {Array<{id:string,file:File,previewUrl:string,path?:string,url?:string,status:'uploading'|'done'|'error',error?:string}>} */
  let imageItems = [];
  let mapReady = false;
  let locationMap = null;
  let mapDraftLat = null;
  let mapDraftLon = null;
  let mapFullscreen = false;
  const DEFAULT_LAT = 35.6892;
  const DEFAULT_LON = 51.389;
  const DEFAULT_ZOOM = 12;
  let isSubmitting = false;

  function parseDigits(str) {
    if (!str) return 0;
    let s = String(str);
    const fa = '۰۱۲۳۴۵۶۷۸۹';
    for (let i = 0; i < fa.length; i++) s = s.split(fa[i]).join(String(i));
    s = s.replace(/[^\d]/g, '');
    return parseInt(s, 10) || 0;
  }

  function fmt(n) {
    return n > 0 ? n.toLocaleString('fa-IR') : '—';
  }

  function rawFrom(el) {
    if (!el) return 0;
    const v = el.dataset.rawValue || el.value || '';
    return parseDigits(v);
  }

  const isEdit = form.dataset.isEdit === '1';
  const DRAFT_KEY = 'vinor_express_form_draft::' + window.location.pathname;
  const DRAFT_TTL_MS = 7 * 24 * 60 * 60 * 1000;
  let restoringDraft = false;

  function recalc() {
    const size = rawFrom($('input[name="size"]', form));
    const price = rawFrom($('input[name="price_total"]', form));
    const pct = parseFloat($('#express_commission_pct')?.value || '0') || 0;
    const ppm = size > 0 && price > 0 ? Math.round(price / size) : 0;
    const comm = price > 0 && pct > 0 ? Math.round(price * (pct / 100)) : 0;

    const ppmEl = $('#price_per_meter', form);
    if (ppmEl) {
      ppmEl.dataset.rawValue = ppm > 0 ? String(ppm) : '';
      ppmEl.value = ppm > 0 ? fmt(ppm) : '';
    }
    const commEl = $('#express_commission_amount', form);
    if (commEl) {
      commEl.dataset.rawValue = comm > 0 ? String(comm) : '';
      commEl.value = comm > 0 ? fmt(comm) : '';
    }
  }

  function hookIntInput(el) {
    el.addEventListener('input', () => {
      const digits = (el.value || '').replace(/[^\d۰-۹]/g, '');
      let cleaned = digits;
      const fa = '۰۱۲۳۴۵۶۷۸۹';
      for (let i = 0; i < fa.length; i++) cleaned = cleaned.split(fa[i]).join(String(i));
      cleaned = cleaned.replace(/[^\d]/g, '');
      el.dataset.rawValue = cleaned;
      el.value = digits;
      recalc();
    });
    el.addEventListener('blur', () => {
      const n = parseDigits(el.value);
      el.dataset.rawValue = n ? String(n) : '';
      el.value = n ? fmt(n) : '';
      recalc();
    });
  }

  $$('[data-format-int]', form).forEach(hookIntInput);
  $('#express_commission_pct', form)?.addEventListener('input', recalc);

  function initIntFieldsFromDom() {
    $$('[data-format-int]', form).forEach((el) => {
      const n = parseDigits(el.value);
      if (n > 0) {
        el.dataset.rawValue = String(n);
        if (!el.readOnly) el.value = fmt(n);
      }
    });
  }
  initIntFieldsFromDom();

  // Images — آپلود فوری مثل دیوار
  const dropzone = $('#dropzone', form);
  const imagesInput = $('#imagesInput', form);
  const preview = $('#imagePreview', form);
  const hiddenFields = $('#uploadedImagesFields', form);

  function newImageId() {
    return 'img_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
  }

  function imageUrlFromPath(path) {
    const p = String(path || '').trim();
    if (!p) return '';
    if (p.includes('://')) return p;
    if (p.startsWith('/')) return p;
    if (p.startsWith('uploads/')) return '/' + p;
    return '/uploads/' + p.replace(/^\/+/, '');
  }

  function restoreImagesFromForm() {
    if (!hiddenFields) return;
    $$('input[name="images"]', hiddenFields).forEach((inp) => {
      const path = (inp.value || '').trim();
      if (!path) return;
      const url = imageUrlFromPath(path);
      imageItems.push({
        id: newImageId(),
        file: null,
        previewUrl: url,
        path,
        url,
        status: 'done',
      });
    });
    if (imageItems.length) renderPreviews();
  }

  restoreImagesFromForm();

  function syncHiddenImageFields() {
    if (!hiddenFields) return;
    hiddenFields.innerHTML = '';
    imageItems
      .filter((item) => item.status === 'done' && item.path)
      .forEach((item) => {
        const inp = document.createElement('input');
        inp.type = 'hidden';
        inp.name = 'images';
        inp.value = item.path;
        hiddenFields.appendChild(inp);
      });
  }

  function displaySrc(item) {
    if (item.status === 'done' && item.url) return item.url;
    return item.previewUrl;
  }

  function renderPreviews() {
    if (!preview) return;
    preview.innerHTML = '';
    imageItems.forEach((item) => {
      const div = document.createElement('div');
      div.className =
        'dv-thumb' +
        (item.status === 'uploading' ? ' is-uploading' : '') +
        (item.status === 'error' ? ' is-error' : '');
      div.dataset.id = item.id;

      const img = document.createElement('img');
      img.src = displaySrc(item);
      img.alt = '';
      img.className = 'w-full h-full object-cover';
      div.appendChild(img);

      if (item.status === 'uploading') {
        const overlay = document.createElement('div');
        overlay.className = 'dv-thumb-overlay';
        overlay.innerHTML = '<i class="fa-solid fa-spinner fa-spin text-lg"></i>';
        div.appendChild(overlay);
      } else if (item.status === 'error') {
        const overlay = document.createElement('div');
        overlay.className = 'dv-thumb-overlay';
        overlay.innerHTML =
          '<button type="button" class="img-retry text-[10px] font-bold px-2 py-1 rounded-full bg-white dark:bg-gray-900 text-red-600 shadow">تلاش مجدد</button>';
        div.appendChild(overlay);
      } else if (item.status === 'done') {
        const badge = document.createElement('span');
        badge.className = 'dv-thumb-badge';
        badge.textContent = 'آپلود شد';
        div.appendChild(badge);
      }

      const rm = document.createElement('button');
      rm.type = 'button';
      rm.className =
        'img-rm absolute top-1 left-1 w-6 h-6 rounded-full bg-black/55 text-white text-xs grid place-items-center';
      rm.setAttribute('data-id', item.id);
      rm.innerHTML = '×';
      div.appendChild(rm);

      preview.appendChild(div);
    });
  }

  function removeImage(id) {
    const idx = imageItems.findIndex((x) => x.id === id);
    if (idx < 0) return;
    const item = imageItems[idx];
    if (item.previewUrl && item.file) URL.revokeObjectURL(item.previewUrl);
    imageItems.splice(idx, 1);
    syncHiddenImageFields();
    renderPreviews();
  }

  async function uploadImageItem(item) {
    if (!uploadUrl) {
      item.status = 'error';
      item.error = 'آدرس آپلود تنظیم نشده';
      renderPreviews();
      return;
    }
    item.status = 'uploading';
    item.error = '';
    renderPreviews();

    const fd = new FormData();
    fd.append('file', item.file);
    const token = csrfToken();
    if (token) fd.append('csrf_token', token);

    try {
      const res = await fetch(uploadUrl, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
        headers: token ? { 'X-CSRFToken': token } : {},
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        throw new Error(data.error || 'آپلود ناموفق بود');
      }
      item.status = 'done';
      item.path = data.path;
      item.url = data.url || data.path;
      syncHiddenImageFields();
    } catch (err) {
      item.status = 'error';
      item.error = err && err.message ? err.message : 'خطا در آپلود';
    }
    renderPreviews();
  }

  function queueImages(files) {
    const list = Array.from(files || []).filter((f) => f && f.type && f.type.startsWith('image/'));
    if (!list.length) return;

    const slots = MAX_IMAGES - imageItems.length;
    if (slots <= 0) {
      alert('حداکثر ' + MAX_IMAGES + ' تصویر مجاز است.');
      return;
    }

    list.slice(0, slots).forEach((file) => {
      const item = {
        id: newImageId(),
        file,
        previewUrl: URL.createObjectURL(file),
        status: 'uploading',
      };
      imageItems.push(item);
      uploadImageItem(item);
    });

    if (list.length > slots) {
      alert('فقط ' + slots + ' تصویر دیگر قابل افزودن است.');
    }

    renderPreviews();
  }

  function hasPendingUploads() {
    return (
      imageItems.some((item) => item.status === 'uploading') ||
      mediaUploads.some((m) => m.status === 'uploading')
    );
  }

  function hasUploadErrors() {
    return (
      imageItems.some((item) => item.status === 'error') ||
      mediaUploads.some((m) => m.status === 'error')
    );
  }

  async function postUploadFile(url, file) {
    if (!url) throw new Error('آدرس آپلود تنظیم نشده');
    const fd = new FormData();
    fd.append('file', file);
    const token = csrfToken();
    if (token) fd.append('csrf_token', token);
    const res = await fetch(url, {
      method: 'POST',
      body: fd,
      credentials: 'same-origin',
      headers: token ? { 'X-CSRFToken': token } : {},
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      throw new Error(data.error || 'آپلود ناموفق بود');
    }
    return data;
  }

  function mediaUrlFromPath(path) {
    const p = String(path || '').trim();
    if (!p) return '';
    if (p.includes('://')) return p;
    if (p.startsWith('/')) return p;
    if (p.startsWith('uploads/')) return '/' + p;
    return p;
  }

  /** @type {Array<{key:string,status:'idle'|'uploading'|'done'|'error',path?:string,url?:string,name?:string,file?:File,error?:string}>} */
  const mediaUploads = [];

  function getMediaState(key) {
    let state = mediaUploads.find((m) => m.key === key);
    if (!state) {
      state = { key, status: 'idle' };
      mediaUploads.push(state);
    }
    return state;
  }

  function setClearVisible(clearEl, visible) {
    if (!clearEl) return;
    clearEl.classList.toggle('hidden', !visible);
    clearEl.hidden = !visible;
    clearEl.style.display = visible ? 'grid' : 'none';
  }

  function setPickerUi(pickBtn, state, displayName) {
    if (!pickBtn) return;
    const nameEl = pickBtn.querySelector('.doc-pick-name') || pickBtn.querySelector('#videoFileName');
    const actionEl = pickBtn.querySelector('.doc-pick-action') || pickBtn.querySelector('#videoPickAction');
    const clearEl = pickBtn.querySelector('.doc-pick-clear') || pickBtn.querySelector('#videoClear');

    pickBtn.classList.remove('has-file', 'is-uploading', 'is-error');

    if (state.status === 'uploading') {
      pickBtn.classList.add('is-uploading');
      if (actionEl) actionEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin text-xs"></i>';
      setClearVisible(clearEl, false);
      return;
    }

    if (state.status === 'error') {
      pickBtn.classList.add('is-error');
      if (nameEl) {
        nameEl.textContent = state.error || 'خطا در آپلود';
        nameEl.classList.remove('hidden');
      }
      if (actionEl) actionEl.textContent = 'تلاش مجدد';
      setClearVisible(clearEl, true);
      return;
    }

    if (state.status === 'done' && state.path) {
      pickBtn.classList.add('has-file');
      if (nameEl) {
        nameEl.textContent = displayName || state.name || state.path;
        nameEl.classList.remove('hidden');
      }
      if (actionEl) actionEl.textContent = 'تغییر';
      setClearVisible(clearEl, true);
      return;
    }

    if (nameEl) {
      nameEl.textContent = '';
      nameEl.classList.add('hidden');
    }
    if (actionEl) actionEl.textContent = 'انتخاب';
    setClearVisible(clearEl, false);
  }

  $$('.dv-media-pick__clear', form).forEach((el) => {
    if (el.classList.contains('hidden') || el.hidden) setClearVisible(el, false);
  });

  async function uploadMediaItem(state, pickBtn, hiddenEl, url, file, displayName) {
    state.file = file;
    state.status = 'uploading';
    state.error = '';
    setPickerUi(pickBtn, state, displayName);
    try {
      const data = await postUploadFile(url, file);
      state.status = 'done';
      state.path = data.path;
      state.url = data.url || mediaUrlFromPath(data.path);
      state.name = data.name || file.name;
      if (hiddenEl) hiddenEl.value = data.path;
    } catch (err) {
      state.status = 'error';
      state.error = err && err.message ? err.message : 'خطا در آپلود';
      if (hiddenEl) hiddenEl.value = '';
    }
    setPickerUi(pickBtn, state, displayName || file.name);
    return state;
  }

  function clearMediaItem(state, pickBtn, hiddenEl, inputEl, onClear) {
    state.status = 'idle';
    state.path = '';
    state.url = '';
    state.name = '';
    state.file = null;
    state.error = '';
    if (hiddenEl) hiddenEl.value = '';
    if (inputEl) inputEl.value = '';
    setPickerUi(pickBtn, state);
    if (onClear) onClear();
  }

  dropzone?.addEventListener('click', () => imagesInput?.click());
  dropzone?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      imagesInput?.click();
    }
  });
  dropzone?.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropzone.classList.add('ring-2', 'ring-blue-400');
  });
  dropzone?.addEventListener('dragleave', () => {
    dropzone.classList.remove('ring-2', 'ring-blue-400');
  });
  dropzone?.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('ring-2', 'ring-blue-400');
    if (e.dataTransfer?.files?.length) queueImages(e.dataTransfer.files);
  });

  imagesInput?.addEventListener('change', (e) => {
    if (e.target.files?.length) queueImages(e.target.files);
    e.target.value = '';
  });

  preview?.addEventListener('click', (e) => {
    const rm = e.target.closest('.img-rm');
    if (rm) {
      removeImage(rm.getAttribute('data-id'));
      return;
    }
    const retry = e.target.closest('.img-retry');
    if (retry) {
      const wrap = retry.closest('[data-id]');
      const id = wrap?.getAttribute('data-id');
      const item = imageItems.find((x) => x.id === id);
      if (item) uploadImageItem(item);
    }
  });

  // Video & documents — آپلود فوری مثل عکس
  let videoObjectUrl = null;

  const videoPick = $('#videoPick', form);
  const videoInput = $('#videoInput', form);
  const uploadedVideoPath = $('#uploadedVideoPath', form);
  const videoPreviewWrap = $('#videoPreviewWrap');
  const videoPreview = $('#videoPreview');
  const videoState = getMediaState('video');

  function clearVideoPreview() {
    if (videoObjectUrl) {
      URL.revokeObjectURL(videoObjectUrl);
      videoObjectUrl = null;
    }
    videoPreviewWrap?.classList.add('hidden');
    if (videoPreview) videoPreview.removeAttribute('src');
  }

  function showVideoPreview(fileOrUrl) {
    if (!videoPreview) return;
    if (videoObjectUrl) {
      URL.revokeObjectURL(videoObjectUrl);
      videoObjectUrl = null;
    }
    if (fileOrUrl instanceof File) {
      videoObjectUrl = URL.createObjectURL(fileOrUrl);
      videoPreview.src = videoObjectUrl;
    } else if (fileOrUrl) {
      videoPreview.src = fileOrUrl;
    }
    videoPreviewWrap?.classList.remove('hidden');
  }

  function restoreVideoFromForm() {
    const path = (uploadedVideoPath?.value || '').trim();
    if (!path) return;
    videoState.status = 'done';
    videoState.path = path;
    videoState.url = mediaUrlFromPath(path);
    videoState.name = path.split('/').pop() || path;
    setPickerUi(videoPick, videoState, videoState.name);
    showVideoPreview(videoState.url);
  }
  restoreVideoFromForm();

  videoPick?.addEventListener('click', (e) => {
    if (e.target.closest('#videoClear') || e.target.closest('.doc-pick-clear')) return;
    if (videoState.status === 'uploading') return;
    if (videoState.status === 'error' && videoState.file) {
      uploadMediaItem(videoState, videoPick, uploadedVideoPath, uploadVideoUrl, videoState.file);
      return;
    }
    videoInput?.click();
  });

  $('#videoClear')?.addEventListener('click', (e) => {
    e.stopPropagation();
    clearMediaItem(videoState, videoPick, uploadedVideoPath, videoInput, clearVideoPreview);
  });
  $('#videoClear')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      e.stopPropagation();
      clearMediaItem(videoState, videoPick, uploadedVideoPath, videoInput, clearVideoPreview);
    }
  });

  videoInput?.addEventListener('change', async () => {
    const file = videoInput.files?.[0];
    if (!file) return;
    showVideoPreview(file);
    await uploadMediaItem(videoState, videoPick, uploadedVideoPath, uploadVideoUrl, file, file.name);
    videoInput.value = '';
    if (videoState.status === 'done' && videoState.url) {
      showVideoPreview(videoState.url);
    }
  });

  function bindDocPick(pickBtn) {
    const inputId = pickBtn.getAttribute('data-input');
    const hiddenId = pickBtn.getAttribute('data-hidden');
    const input = inputId ? document.getElementById(inputId) : null;
    const hiddenEl = hiddenId ? document.getElementById(hiddenId) : null;
    if (!input) return;

    const key = hiddenId || inputId;
    const state = getMediaState(key);
    const clearEl = pickBtn.querySelector('.doc-pick-clear');

    function restoreDocFromForm() {
      const path = (hiddenEl?.value || '').trim();
      if (!path) return;
      state.status = 'done';
      state.path = path;
      state.name = path.replace(/^draft_\d+_/, '') || path.split('/').pop() || path;
      setPickerUi(pickBtn, state, state.name);
    }
    restoreDocFromForm();

    pickBtn.addEventListener('click', (e) => {
      if (e.target.closest('.doc-pick-clear')) return;
      if (state.status === 'uploading') return;
      if (state.status === 'error' && state.file) {
        uploadMediaItem(state, pickBtn, hiddenEl, uploadDocumentUrl, state.file);
        return;
      }
      input.click();
    });

    clearEl?.addEventListener('click', (e) => {
      e.stopPropagation();
      clearMediaItem(state, pickBtn, hiddenEl, input);
    });
    clearEl?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        e.stopPropagation();
        clearMediaItem(state, pickBtn, hiddenEl, input);
      }
    });

    input.addEventListener('change', async () => {
      const file = input.files?.[0];
      if (!file) return;
      await uploadMediaItem(state, pickBtn, hiddenEl, uploadDocumentUrl, file, file.name);
      input.value = '';
    });
  }

  $$('.doc-pick', form).forEach(bindDocPick);

  // Payment / installments
  const pm = $('#payment_method', form);
  const instBox = $('#installmentsBox', form);
  const instRows = $('#installmentsRows', form);
  const addInst = $('#addInstallmentRow', form);

  function instRowHtml(m, a) {
    return (
      '<div class="installment-row grid grid-cols-[1fr_1fr_auto] gap-2 items-end p-2 rounded-lg bg-gray-50 dark:bg-gray-950 border border-gray-100 dark:border-gray-800">' +
      '<div><label class="text-[10px] text-gray-500">ماه</label>' +
      '<input type="number" min="1" name="installment_months[]" value="' + (m || '') + '" class="dv-inp ad-inp text-sm !border !border-gray-200 dark:!border-gray-700 !rounded-lg !px-2 !py-1.5 !bg-white dark:!bg-gray-900"></div>' +
      '<div><label class="text-[10px] text-gray-500">مبلغ</label>' +
      '<input type="text" inputmode="numeric" name="installment_amounts[]" value="' + (a || '') + '" data-format-int class="dv-inp ad-inp text-sm !border !border-gray-200 dark:!border-gray-700 !rounded-lg !px-2 !py-1.5 !bg-white dark:!bg-gray-900"></div>' +
      '<button type="button" class="remove-installment w-9 h-9 rounded-lg border border-gray-200 dark:border-gray-700 text-red-500 hover:bg-red-50 dark:hover:bg-red-950/30"><i class="fa-solid fa-trash text-xs"></i></button></div>'
    );
  }

  function toggleInst() {
    const v = (pm?.value || '').trim();
    if (!instBox) return;
    if (v === 'اقساطی') {
      instBox.classList.remove('hidden');
      if (!instRows.querySelector('.installment-row')) {
        instRows.insertAdjacentHTML('beforeend', instRowHtml('', ''));
        const row = instRows.querySelector('.installment-row');
        const amt = row && $('input[name="installment_amounts[]"]', row);
        if (amt) hookIntInput(amt);
      }
    } else {
      instBox.classList.add('hidden');
    }
  }

  pm?.addEventListener('change', toggleInst);
  addInst?.addEventListener('click', () => {
    instRows.insertAdjacentHTML('beforeend', instRowHtml('', ''));
    const row = instRows.lastElementChild;
    const amt = row && $('input[name="installment_amounts[]"]', row);
    if (amt) hookIntInput(amt);
  });
  instRows?.addEventListener('click', (e) => {
    const btn = e.target.closest('.remove-installment');
    if (btn) btn.closest('.installment-row')?.remove();
  });
  $$('input[name="installment_amounts[]"]', instRows).forEach(hookIntInput);
  toggleInst();

  function collectDraftValues() {
    /** @type {Record<string, string[]>} */
    const values = {};
    const fd = new FormData(form);
    fd.forEach((value, key) => {
      if (key === 'csrf_token') return;
      if (!values[key]) values[key] = [];
      values[key].push(String(value == null ? '' : value));
    });

    // Checkboxهایی که انتخاب نشده‌اند در FormData نیستند؛ برای بازیابی دقیق ثبت‌شان می‌کنیم.
    $$('input[type="checkbox"][name]', form).forEach((el) => {
      const name = el.name;
      if (!name) return;
      if (!values[name]) values[name] = [];
      if (el.checked) {
        const val = String(el.value || 'on');
        if (!values[name].includes(val)) values[name].push(val);
      }
    });
    return values;
  }

  function saveDraft() {
    if (isSubmitting || restoringDraft || isEdit) return;
    try {
      const payload = {
        ts: Date.now(),
        values: collectDraftValues(),
      };
      localStorage.setItem(DRAFT_KEY, JSON.stringify(payload));
    } catch (_) {}
  }

  function restoreDraft() {
    if (isEdit) return;
    let raw = null;
    try {
      raw = localStorage.getItem(DRAFT_KEY);
    } catch (_) {
      raw = null;
    }
    if (!raw) return;

    let payload = null;
    try {
      payload = JSON.parse(raw);
    } catch (_) {
      return;
    }
    if (!payload || !payload.values || typeof payload.values !== 'object') return;
    if (!payload.ts || Date.now() - Number(payload.ts) > DRAFT_TTL_MS) {
      try {
        localStorage.removeItem(DRAFT_KEY);
      } catch (_) {}
      return;
    }

    // اگر کاربر چیزی در فرم وارد کرده، بازیابی خودکار نکن.
    const hasUserInput = $$('input[name], select[name], textarea[name]', form).some((el) => {
      if (!el.name || el.name === 'csrf_token') return false;
      if (el.type === 'file') return false;
      if (el.type === 'checkbox' || el.type === 'radio') return el.checked;
      return String(el.value || '').trim() !== '';
    });
    if (hasUserInput) return;

    const values = payload.values;
    restoringDraft = true;

    // ساده‌ها
    $$('input[name], select[name], textarea[name]', form).forEach((el) => {
      const name = el.name;
      if (!name || name === 'csrf_token') return;
      if (el.type === 'file') return;
      const arr = Array.isArray(values[name]) ? values[name] : [];

      if (el.type === 'checkbox') {
        const val = String(el.value || 'on');
        el.checked = arr.includes(val);
        return;
      }
      if (el.type === 'radio') {
        el.checked = arr.includes(String(el.value || ''));
        return;
      }
      if (el.tagName === 'SELECT' && el.multiple) {
        Array.from(el.options).forEach((opt) => {
          opt.selected = arr.includes(opt.value);
        });
        return;
      }
      const first = arr.length ? arr[0] : '';
      el.value = first;
    });

    // اقساط (ردیف‌های پویا)
    const months = Array.isArray(values['installment_months[]']) ? values['installment_months[]'] : [];
    const amounts = Array.isArray(values['installment_amounts[]']) ? values['installment_amounts[]'] : [];
    if (instRows) {
      instRows.innerHTML = '';
      const rowsCount = Math.max(months.length, amounts.length);
      for (let i = 0; i < rowsCount; i++) {
        instRows.insertAdjacentHTML('beforeend', instRowHtml(months[i] || '', amounts[i] || ''));
      }
      $$('input[name="installment_amounts[]"]', instRows).forEach(hookIntInput);
    }
    toggleInst();

    // تصاویر hidden
    if (hiddenFields) {
      hiddenFields.innerHTML = '';
      const imgs = Array.isArray(values.images) ? values.images : [];
      imgs.forEach((img) => {
        if (!img) return;
        const inp = document.createElement('input');
        inp.type = 'hidden';
        inp.name = 'images';
        inp.value = img;
        hiddenFields.appendChild(inp);
      });
      imageItems = [];
      restoreImagesFromForm();
    }

    restoreVideoFromForm();
    $$('.doc-pick', form).forEach((pickBtn) => {
      const inputId = pickBtn.getAttribute('data-input');
      const hiddenId = pickBtn.getAttribute('data-hidden');
      const hiddenEl = hiddenId ? document.getElementById(hiddenId) : null;
      const key = hiddenId || inputId;
      if (!hiddenEl || !key) return;
      const state = getMediaState(key);
      const path = (hiddenEl.value || '').trim();
      if (!path) return;
      state.status = 'done';
      state.path = path;
      state.name = path.replace(/^draft_\d+_/, '') || path.split('/').pop() || path;
      setPickerUi(pickBtn, state, state.name);
    });

    initIntFieldsFromDom();
    recalc();
    syncMapStatus();
    restoringDraft = false;
  }

  restoreDraft();
  const debouncedSaveDraft = (() => {
    let t = 0;
    return () => {
      clearTimeout(t);
      t = window.setTimeout(saveDraft, 350);
    };
  })();
  form.addEventListener('input', debouncedSaveDraft);
  form.addEventListener('change', debouncedSaveDraft);

  // نقشه — سبک دیوار (پین ثابت وسط، جابه‌جایی نقشه)
  const mapLocationRow = $('#mapLocationRow', form);
  const mapWrap = $('#mapWrap', form);
  const mapLocationHint = $('#mapLocationHint', form);
  const mapLocationAction = $('#mapLocationAction', form);
  const latEl = $('#latitude', form);
  const lonEl = $('#longitude', form);

  function hasMapCoords() {
    const lat = parseFloat(latEl?.value);
    const lon = parseFloat(lonEl?.value);
    return Number.isFinite(lat) && Number.isFinite(lon);
  }

  function getMapCoords() {
    if (hasMapCoords()) {
      return {
        lat: parseFloat(latEl.value),
        lon: parseFloat(lonEl.value),
      };
    }
    return { lat: DEFAULT_LAT, lon: DEFAULT_LON };
  }

  function formatCoord(n) {
    return Number(n).toFixed(5);
  }

  function syncMapStatus() {
    if (!mapLocationHint || !mapLocationRow) return;
    if (hasMapCoords()) {
      mapLocationRow.classList.add('has-location');
      mapLocationHint.textContent =
        'موقعیت ثبت شد · ' + formatCoord(latEl.value) + ' ، ' + formatCoord(lonEl.value);
      mapLocationHint.classList.add('is-set');
      if (mapLocationAction) mapLocationAction.textContent = 'تغییر';
    } else {
      mapLocationRow.classList.remove('has-location');
      mapLocationHint.textContent = 'برای نمایش دقیق‌تر روی نقشه، محل تقریبی را مشخص کنید';
      mapLocationHint.classList.remove('is-set');
      if (mapLocationAction) mapLocationAction.textContent = 'انتخاب';
    }
  }

  function updateCoords(lat, lon) {
    if (latEl) latEl.value = Number(lat).toFixed(6);
    if (lonEl) lonEl.value = Number(lon).toFixed(6);
  }

  function updateDraftFromMapCenter() {
    if (!locationMap) return;
    const c = locationMap.getCenter();
    mapDraftLat = c.lat;
    mapDraftLon = c.lng;
    if (mapLocationHint && mapWrap && !mapWrap.classList.contains('hidden')) {
      mapLocationHint.textContent =
        'موقعیت انتخابی · ' + formatCoord(mapDraftLat) + ' ، ' + formatCoord(mapDraftLon);
      mapLocationHint.classList.add('is-set');
    }
  }

  function commitDraftCoords() {
    if (mapDraftLat == null || mapDraftLon == null) {
      updateDraftFromMapCenter();
    }
    if (mapDraftLat != null && mapDraftLon != null) {
      updateCoords(mapDraftLat, mapDraftLon);
    }
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      if (document.querySelector('script[src="' + src + '"]')) {
        resolve();
        return;
      }
      const s = document.createElement('script');
      s.src = src;
      s.onload = resolve;
      s.onerror = reject;
      document.head.appendChild(s);
    });
  }

  function loadCss(href) {
    if (document.querySelector('link[href="' + href + '"]')) return;
    const l = document.createElement('link');
    l.rel = 'stylesheet';
    l.href = href;
    document.head.appendChild(l);
  }

  async function ensureMap() {
    if (mapReady && locationMap) {
      setTimeout(() => locationMap.invalidateSize(), 80);
      return;
    }
    const css = form.dataset.leafletCss;
    const js = form.dataset.leafletJs;
    if (css) loadCss(css);
    if (js) await loadScript(js);
    initMap();
  }

  function initMap() {
    if (mapReady || !$('#locationMap') || typeof L === 'undefined') return;
    const { lat, lon } = getMapCoords();
    const zoom = hasMapCoords() ? 15 : DEFAULT_ZOOM;

    locationMap = L.map('locationMap', {
      zoomControl: true,
      attributionControl: true,
    }).setView([lat, lon], zoom);

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap',
    }).addTo(locationMap);

    locationMap.on('moveend', updateDraftFromMapCenter);
    locationMap.on('zoomend', updateDraftFromMapCenter);

    mapReady = true;
    setTimeout(() => {
      locationMap.invalidateSize();
      updateDraftFromMapCenter();
    }, 120);
  }

  function setMapFullscreen(on) {
    mapFullscreen = !!on;
    mapWrap?.classList.toggle('is-fullscreen', mapFullscreen);
    document.body.classList.toggle('dv-map-fs-lock', mapFullscreen);
    const btn = $('#mapFullscreenBtn');
    const closeBtn = $('#mapFullscreenClose');
    if (btn) {
      btn.innerHTML = mapFullscreen
        ? '<i class="fa-solid fa-compress" aria-hidden="true"></i>'
        : '<i class="fa-solid fa-expand" aria-hidden="true"></i>';
      btn.setAttribute('aria-label', mapFullscreen ? 'خروج از تمام‌صفحه' : 'تمام‌صفحه');
    }
    if (closeBtn) {
      closeBtn.setAttribute('aria-label', mapFullscreen ? 'خروج از تمام‌صفحه' : 'بستن');
    }
    setTimeout(() => locationMap?.invalidateSize(), 150);
  }

  function setMapOpen(open, opts) {
    opts = opts || {};
    if (!mapWrap || !mapLocationRow) return;
    if (open) {
      mapWrap.classList.remove('hidden');
      mapWrap.setAttribute('aria-hidden', 'false');
      mapLocationRow.classList.add('is-open');
      mapLocationRow.setAttribute('aria-expanded', 'true');
      if (mapLocationAction) mapLocationAction.textContent = 'بستن';
      if (hasMapCoords()) {
        mapDraftLat = parseFloat(latEl.value);
        mapDraftLon = parseFloat(lonEl.value);
      }
    } else {
      setMapFullscreen(false);
      mapWrap.classList.add('hidden');
      mapWrap.setAttribute('aria-hidden', 'true');
      mapLocationRow.classList.remove('is-open');
      mapLocationRow.setAttribute('aria-expanded', 'false');
      if (!opts.skipStatus) syncMapStatus();
    }
  }

  async function openMapPanel() {
    await ensureMap();
    const { lat, lon } = getMapCoords();
    locationMap?.setView([lat, lon], hasMapCoords() ? 15 : DEFAULT_ZOOM);
    setTimeout(() => {
      locationMap?.invalidateSize();
      updateDraftFromMapCenter();
    }, 100);
  }

  mapLocationRow?.addEventListener('click', async () => {
    const isOpen = !mapWrap?.classList.contains('hidden');
    if (isOpen) {
      setMapOpen(false);
      return;
    }
    setMapOpen(true);
    await openMapPanel();
  });

  $('#confirmMapBtn')?.addEventListener('click', () => {
    commitDraftCoords();
    syncMapStatus();
    setMapFullscreen(false);
    setMapOpen(false);
  });

  $('#mapFullscreenBtn')?.addEventListener('click', (e) => {
    e.stopPropagation();
    setMapFullscreen(!mapFullscreen);
  });

  $('#mapFullscreenClose')?.addEventListener('click', (e) => {
    e.stopPropagation();
    setMapFullscreen(false);
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && mapFullscreen) {
      e.preventDefault();
      setMapFullscreen(false);
    }
  });

  $('#clearMapBtn')?.addEventListener('click', () => {
    if (latEl) latEl.value = '';
    if (lonEl) lonEl.value = '';
    mapDraftLat = null;
    mapDraftLon = null;
    syncMapStatus();
    if (locationMap) {
      locationMap.setView([DEFAULT_LAT, DEFAULT_LON], DEFAULT_ZOOM);
      updateDraftFromMapCenter();
    }
  });

  $('#getCurrentLocationBtn')?.addEventListener('click', async () => {
    const btn = $('#getCurrentLocationBtn');
    if (!navigator.geolocation) {
      alert('مرورگر از موقعیت مکانی پشتیبانی نمی‌کند.');
      return;
    }
    setMapOpen(true);
    await openMapPanel();
    if (btn) btn.disabled = true;
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        locationMap?.setView([lat, lon], 16);
        mapDraftLat = lat;
        mapDraftLon = lon;
        if (mapLocationHint) {
          mapLocationHint.textContent =
            'موقعیت انتخابی · ' + formatCoord(lat) + ' ، ' + formatCoord(lon);
          mapLocationHint.classList.add('is-set');
        }
        if (btn) btn.disabled = false;
      },
      () => {
        alert('دریافت موقعیت ناموفق بود. دسترسی GPS یا اینترنت را بررسی کنید.');
        if (btn) btn.disabled = false;
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 }
    );
  });

  syncMapStatus();

  const deedTypeEl = $('#deed_type', form);
  const deedShareRow = $('#deedShareRow');
  const deedTrackingRow = $('#deedTrackingRow');
  const requirePublish = form.dataset.requirePublish === '1';
  function syncDeedRows() {
    const v = (deedTypeEl?.value || '').trim();
    deedShareRow?.classList.toggle('hidden', v !== 'mosha');
    deedTrackingRow?.classList.toggle('hidden', v !== 'qolnameh');
  }
  deedTypeEl?.addEventListener('change', syncDeedRows);
  syncDeedRows();

  // Submit
  form.addEventListener('submit', (e) => {
    if (isSubmitting) {
      e.preventDefault();
      return;
    }
    if (hasPendingUploads()) {
      e.preventDefault();
      alert('لطفاً تا پایان آپلود فایل‌ها (تصویر، ویدئو یا مدرک) صبر کنید.');
      return;
    }
    if (hasUploadErrors()) {
      e.preventDefault();
      alert('برخی فایل‌ها آپلود نشده‌اند. آن‌ها را حذف کنید یا دوباره تلاش کنید.');
      return;
    }

    const title = $('input[name="title"]', form)?.value.trim();
    const location = $('input[name="location"]', form)?.value.trim();
    const city = $('select[name="city"]', form)?.value.trim();
    const sizeEl = $('input[name="size"]', form);
    const priceEl = $('input[name="price_total"]', form);
    const sizeNum = rawFrom(sizeEl);
    const priceNum = rawFrom(priceEl);
    const paymentMethod = (pm?.value || '').trim();
    const contactEl = $('input[name="vinor_contact"]', form);
    const contact = contactEl ? contactEl.value.trim() : '';

    if (!title || !location || !city || !sizeNum || !priceNum) {
      e.preventDefault();
      alert('عنوان، شهر، موقعیت، متراژ و قیمت الزامی است.');
      return;
    }
    if (title.length < 10) {
      e.preventDefault();
      alert('عنوان باید حداقل ۱۰ کاراکتر باشد.');
      return;
    }
    if (requirePublish && !paymentMethod) {
      e.preventDefault();
      alert('نحوه پرداخت را انتخاب کنید.');
      return;
    }
    if (requirePublish) {
      const deedType = (deedTypeEl?.value || '').trim();
      if (!deedType) {
        e.preventDefault();
        alert('نوع سند را انتخاب کنید.');
        return;
      }
      if (deedType === 'mosha') {
        const shareRaw = ($('#deed_share_pct', form)?.value || '').trim().replace('%', '').replace('٪', '').replace(',', '.');
        const share = parseFloat(shareRaw);
        if (!shareRaw || isNaN(share)) {
          e.preventDefault();
          alert('برای سند مشاع، درصد سهم را وارد کنید.');
          return;
        }
        if (share <= 0 || share > 100) {
          e.preventDefault();
          alert('درصد سهم مشاع باید بیشتر از صفر و حداکثر ۱۰۰ باشد.');
          return;
        }
      }
      const hiddenImgs = $$('#uploadedImagesFields input[name="images"]', form).filter((inp) => inp.value.trim());
      const doneImgs = imageItems.filter((it) => it.status === 'done' && it.path);
      if (hiddenImgs.length + doneImgs.length < 1) {
        e.preventDefault();
        alert('برای انتشار، حداقل یک عکس از ملک لازم است.');
        return;
      }
    }
    if (contactEl && (!contact || parseDigits(contact).length < 10)) {
      e.preventDefault();
      alert('شماره تماس پشتیبانی معتبر نیست.');
      return;
    }
    if (paymentMethod === 'اقساطی') {
      const ok = $$('.installment-row', instRows).some((r) => {
        const m = parseDigits($('input[name="installment_months[]"]', r)?.value);
        const a = parseDigits($('input[name="installment_amounts[]"]', r)?.value);
        return m > 0 && a > 0;
      });
      if (!ok) {
        e.preventDefault();
        alert('حداقل یک قسط معتبر وارد کنید.');
        return;
      }
    }

    sizeEl.value = String(sizeNum);
    priceEl.value = String(priceNum);
    const ppmEl = $('#price_per_meter', form);
    if (ppmEl && sizeNum > 0) ppmEl.value = String(Math.round(priceNum / sizeNum));
    if (contactEl) contactEl.value = String(parseDigits(contact));
    if (paymentMethod === 'اقساطی') {
      $$('.installment-row', instRows).forEach((r) => {
        const aEl = $('input[name="installment_amounts[]"]', r);
        if (aEl) aEl.value = String(parseDigits(aEl.dataset.rawValue || aEl.value));
      });
    }
    syncHiddenImageFields();

    isSubmitting = true;
    const busyLabel = isEdit ? 'در حال ذخیره…' : 'در حال ثبت…';
    document.querySelectorAll('#submitBtn, #submitBtnMobile').forEach((btn) => {
      btn.disabled = true;
      btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin ml-1"></i> ' + busyLabel;
    });
  });

  recalc();
})();
