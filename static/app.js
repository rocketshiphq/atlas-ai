
// ============================================
// Page Selection from Template
// ============================================

// Tracks whether the user has explicitly acknowledged that they're publishing
// under a page different from the template's actor_id. Set by the 'Change Anyway'
// confirmation in handleChangePageClick. Reset every time a new template is
// selected so each template requires a fresh decision.
window.acknowledgedPageChange = false;

// Handle template selection and auto-detect page
async function handleTemplatePageSelection(templateData) {
    // Fresh template = fresh decision; require re-confirm if user later changes
    window.acknowledgedPageChange = false;

    const actorId = templateData?.creative?.actor_id;
    const account = selectedAccount;
    const template = selectedTemplate;
    const sameTemplate = () => selectedAccount === account && selectedTemplate === template;

    // Hide all page sections first
    document.getElementById('page-prompt-section')?.classList.add('hidden');
    document.getElementById('page-confirmation-section')?.classList.add('hidden');
    document.getElementById('page-fallback-section')?.classList.add('hidden');
    document.getElementById('page-loading-section')?.classList.add('hidden');

    if (!actorId) {
        // No actor_id - show fallback dropdown with message
        showPageFallback("Could not detect page from template. Please select manually.");
        return;
    }

    // Wait for pages to be loaded (prevents race condition where this runs before loadPages completes)
    if (typeof pagesLoadedPromise !== 'undefined' && pagesLoadedPromise) {
        document.getElementById('page-loading-section')?.classList.remove('hidden');
        await pagesLoadedPromise;
        if (!sameTemplate()) return;
        document.getElementById('page-loading-section')?.classList.add('hidden');
    }

    const priorPage = selectedPage;
    const stillCurrent = () => sameTemplate() && selectedPage === priorPage;

    // First check if page is already in our local pages list
    let matchingPage = pages.find(p => p.id === actorId);
    console.log('handleTemplatePageSelection - found in pages array:', !!matchingPage, matchingPage ? { id: matchingPage.id } : null);

    let pageLookupError = null;

    // If not found locally, fetch it directly from the API
    if (!matchingPage) {
        // Show loading state while fetching
        document.getElementById('page-loading-section')?.classList.remove('hidden');

        try {
            // Scope to the currently-selected ad account; backend requires this
            // to avoid the cross-account fanout that triggered the team-wide
            // rate-limit incident on May 6.
            const acctId = selectedAccount || '';
            const url = `/api/meta/page/${encodeURIComponent(actorId)}` +
                        (acctId ? `?account_id=${encodeURIComponent(acctId)}` : '');
            const response = await fetch(url);
            if (response.ok) {
                const data = await response.json();
                if (!stillCurrent()) return;
                if (data.page) {
                    matchingPage = data.page;
                    console.log('handleTemplatePageSelection - fetched from API:', { id: matchingPage.id });
                    // Add to local pages array for future lookups
                    pages.push(matchingPage);
                }
            } else {
                const err = await response.json().catch(() => ({}));
                pageLookupError = err.detail || `Could not load template page (HTTP ${response.status}).`;
            }
        } catch (e) {
            console.warn('Could not fetch page by ID:', e);
            pageLookupError = 'Could not check whether the template page is connected to this ad account.';
        }

        if (!stillCurrent()) return;
        // Hide loading state
        document.getElementById('page-loading-section')?.classList.add('hidden');
    }

    if (!matchingPage) {
        // Page not accessible - show fallback dropdown with message
        showPageFallback(pageLookupError || "Template's page is not in your accessible pages. Please select a page.");
        return;
    }

    // Auto-select this page
    selectedPage = { id: matchingPage.id };
    localStorage.setItem('pageId', matchingPage.id);

    // Confirm only after the server accepts this still-current selection.
    if (await autoSaveSelection() && sameTemplate()) showPageConfirmation(matchingPage.name);
}

// Show page confirmation UI
function showPageConfirmation(pageName) {
    document.getElementById('page-prompt-section')?.classList.add('hidden');
    document.getElementById('page-fallback-section')?.classList.add('hidden');
    document.getElementById('page-loading-section')?.classList.add('hidden');

    const section = document.getElementById('page-confirmation-section');
    document.getElementById('confirmed-page-name').textContent = pageName;
    section?.classList.remove('hidden');
}

// Show page fallback dropdown.
//
// SAFETY: when called with a warning message (auto-detect failed), the prior
// page selection MUST be cleared so the user is forced to consciously pick.
// Without this, a stale page from a previous session/template stays visible
// in the dropdown and could be used to publish ads under the wrong page.
function showPageFallback(warningMessage = null, { clearServer = true } = {}) {
    document.getElementById('page-prompt-section')?.classList.add('hidden');
    document.getElementById('page-confirmation-section')?.classList.add('hidden');
    document.getElementById('page-loading-section')?.classList.add('hidden');

    const section = document.getElementById('page-fallback-section');
    const warning = document.getElementById('page-fallback-warning');

    if (warningMessage) {
        // Auto-detect failed: clear any stale selection so we don't leak the
        // previous client's page into this upload.
        if (pageSelect && typeof pageSelect.clear === 'function') {
            pageSelect.clear();
        }
        selectedPage = null;
        try {
            localStorage.removeItem('pageId');
            localStorage.removeItem('pageAccessToken');
        } catch (e) { /* localStorage may be unavailable; non-fatal */ }

        // Also clear server-side session so a page reload doesn't restore
        // the stale page_id from the previous /select-account call.
        if (clearServer && selectedAccount) {
            apiMutation('/api/meta/select-account', {
                body: { account_id: selectedAccount, page_id: '' },
            }).catch(e => console.warn('Could not clear server-side page selection:', e));
        }

        if (warning) {
            warning.textContent = '⚠ ' + warningMessage;
            warning.classList.remove('hidden', 'text-amber-600');
            warning.classList.add('text-red-600', 'font-semibold');
        }
    } else if (warning) {
        warning.classList.add('hidden');
    }

    section?.classList.remove('hidden');
}

// Handle "Change" button click on page confirmation
function handleChangePageClick() {
    const currentPageName = document.getElementById('confirmed-page-name').textContent;

    showWarningModal(
        "Change Publishing Page?",
        `This template was created for "${currentPageName}". Publishing to a different page may cause unexpected results.`,
        "Change Anyway",
        () => {
            // User has consciously opted into a page change. Set the flag so
            // the backend's template-page consistency check accepts the upload.
            window.acknowledgedPageChange = true;
            showPageFallback();
        }
    );
}

// State is now managed in state.js
// All state variables (uploadQueue, pages, ads, etc.) are accessed via
// window globals that proxy to Atlas.state

// Queue Tab Functions are now in queue.js

// Dynamic Ad Mode functions are in dynamic-ad-mode.js

// ============================================
// Recent Folders Management (Google Drive)
// ============================================
function loadRecentFolders() {
    try {
        recentFolders = JSON.parse(localStorage.getItem('atlas_recent_folders') || '[]');
    } catch (e) {
        recentFolders = [];
    }
}

function saveRecentFolder(id, name, path) {
    if (id === 'root') return;

    // Remove if already exists (will re-add at top)
    recentFolders = recentFolders.filter(f => f.id !== id);

    // Add to front
    recentFolders.unshift({
        id,
        name,
        path, // Array of {id, name} for breadcrumb reconstruction
        visitedAt: new Date().toISOString()
    });

    // Keep only 15
    recentFolders = recentFolders.slice(0, 15);
    localStorage.setItem('atlas_recent_folders', JSON.stringify(recentFolders));
}

function clearRecentFolders() {
    recentFolders = [];
    localStorage.removeItem('atlas_recent_folders');
    renderRecentFolders();
}

function renderRecentFolders() {
    const sidebar = document.getElementById('recent-folders-sidebar');
    const list = document.getElementById('recent-folders-list');
    if (!sidebar || !list) return;

    if (recentFolders.length === 0) {
        sidebar.classList.add('hidden');
        return;
    }

    sidebar.classList.remove('hidden');
    const top7 = recentFolders.slice(0, 7);

    list.replaceChildren();
    top7.forEach(folder => {
        const timeAgo = getRelativeTime(folder.visitedAt);

        const row = document.createElement('div');
        row.className = 'flex items-center py-1.5 px-2 hover:bg-gray-200 rounded cursor-pointer group';
        row.title = String(folder.name ?? '');
        row.addEventListener('click', () => jumpToRecentFolder(folder.id));

        const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        icon.setAttribute('class', 'w-4 h-4 text-yellow-500 mr-2 flex-shrink-0');
        icon.setAttribute('fill', 'currentColor');
        icon.setAttribute('viewBox', '0 0 20 20');
        const iconPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        iconPath.setAttribute('d', 'M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z');
        icon.appendChild(iconPath);

        const details = document.createElement('div');
        details.className = 'min-w-0 flex-1';
        const name = document.createElement('p');
        name.className = 'text-sm text-gray-700 truncate';
        name.textContent = String(folder.name ?? '');
        const visited = document.createElement('p');
        visited.className = 'text-xs text-gray-400';
        visited.textContent = String(timeAgo ?? '');
        details.append(name, visited);
        row.append(icon, details);
        list.appendChild(row);
    });
}

function jumpToRecentFolder(folderId) {
    const folder = recentFolders.find(f => f.id === folderId);
    if (!folder) return;

    // Clear search state and hide pill when jumping to a folder
    isSearchMode = false;
    savedSearchQuery = '';
    currentSearchFolderId = null;
    const searchInput = document.getElementById('folder-search');
    if (searchInput) searchInput.value = '';
    const scopePill = document.getElementById('search-scope-pill');
    if (scopePill) scopePill.classList.add('hidden');

    // Restore the full path for breadcrumb
    if (folder.path && Array.isArray(folder.path)) {
        folderPath = folder.path;
    } else {
        folderPath = [{ id: 'root', name: 'My Drive' }, { id: folder.id, name: folder.name }];
    }

    currentFolderId = folderId;
    loadFolderContents(folderId);
}

function getRelativeTime(dateString) {
    const date = new Date(dateString);
    const now = new Date();
    const diffMs = now - date;
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMs / 3600000);
    const diffDays = Math.floor(diffMs / 86400000);

    if (diffMins < 1) return 'Just now';
    if (diffMins < 60) return `${diffMins}m ago`;
    if (diffHours < 24) return `${diffHours}h ago`;
    if (diffDays === 1) return 'Yesterday';
    if (diffDays < 7) return `${diffDays}d ago`;
    return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

// Upload History functions are in upload-history.js

// Resizable panels
(function initResizer() {
    const resizeHandle = document.getElementById('resize-handle');
    const leftPanel = document.getElementById('left-panel');
    const mainContainer = document.getElementById('main-container');

    if (!resizeHandle || !leftPanel || !mainContainer) return;

    let isResizing = false;
    let startX, startWidth;

    resizeHandle.addEventListener('mousedown', (e) => {
        isResizing = true;
        startX = e.clientX;
        startWidth = leftPanel.offsetWidth;
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
    });

    document.addEventListener('mousemove', (e) => {
        if (!isResizing) return;

        const containerWidth = mainContainer.offsetWidth;
        const newWidth = startWidth + (e.clientX - startX);
        const minWidth = 300;
        const maxWidth = containerWidth * 0.6;

        const clampedWidth = Math.max(minWidth, Math.min(maxWidth, newWidth));
        const percentage = (clampedWidth / containerWidth) * 100;

        leftPanel.style.setProperty('--atlas-left-panel-width', percentage + '%');

        // Save to localStorage
        localStorage.setItem('leftPanelWidth', percentage);
    });

    document.addEventListener('mouseup', () => {
        if (isResizing) {
            isResizing = false;
            document.body.style.cursor = '';
            document.body.style.userSelect = '';
        }
    });

    // Restore saved width
    const savedWidth = Number(localStorage.getItem('leftPanelWidth'));
    if (savedWidth > 0 && savedWidth <= 60) {
        leftPanel.style.setProperty('--atlas-left-panel-width', savedWidth + '%');
    }
})();

// updateQueueBadge is now in queue.js

// Searchable Select Component

// Auto-save selection to backend
async function autoSaveSelection() {
    const account = selectedAccount;
    const page = selectedPage;
    if (!account || !page?.id) return false;

    const stillCurrent = () => selectedAccount === account && selectedPage === page;
    let warning = 'Could not save this Page. Please select a Page again.';
    try {
        const { response, data } = await apiMutation('/api/meta/select-account', {
            body: { account_id: account, page_id: page.id }
        });
        if (response.ok) return stillCurrent();
        warning = data?.detail || warning;
    } catch (error) {
        console.error('Error auto-saving selection:', error);
    }

    if (stillCurrent()) {
        // A rejected mutation has not selected this Page on the server.
        // Clear the browser state without issuing another mutation that could
        // overwrite a newer choice while its request is in flight.
        showPageFallback(warning, { clearServer: false });
        if (typeof renderLaunchReview === 'function') renderLaunchReview();
    }
    return false;
}

// Initialize selects
const accountSelect = new SearchableSelect(document.getElementById('account-search-select'), {
    onChange: async (value, data) => {
        selectedAccount = value;
        // Budgets are entered in the ad account's own currency; keep it in
        // state so the create-campaign form can label the field correctly.
        selectedAccountCurrency = data?.currency || null;
        localStorage.setItem('accountId', value);

        // Clear template and adset selections when account changes
        // (they belong to the old account and are no longer valid)
        selectedTemplate = null;
        selectedAdset = null;
        localStorage.removeItem('templateAdId');
        localStorage.removeItem('adSetId');
        // Clear the dropdown UI as well
        if (templateSelect) templateSelect.clear();
        if (adsetSelect) adsetSelect.clear();

        // Clear page state on account change. Pages are scoped to the selected
        // ad account, so a stale page from a different account is both a UX
        // surprise and a real bug (Meta rejects publishing under a page that
        // isn't in the chosen account's promote_pages).
        selectedPage = null;
        localStorage.removeItem('pageId');
        localStorage.removeItem('pageAccessToken');
        if (pageSelect) pageSelect.clear();
        // Reset the pages-loaded promise gate so handleTemplatePageSelection
        // waits on the new account's load, not the previous account's.
        if (typeof initPagesLoadedPromise === 'function') initPagesLoadedPromise();

        // Save account to session directly - don't use autoSaveSelection because
        // page might not be selected yet (autoSaveSelection requires both).
        // Empty page_id explicitly clears the previous account's page from session.
        if (value) {
            try {
                await apiMutation('/api/meta/select-account', {
                    body: { account_id: value, page_id: "" }
                });
            } catch (e) {
                console.error('Error saving account to session:', e);
            }
            // Load pages for the new account and ads/adsets in parallel.
            await Promise.all([loadPages(value), loadAdsAndAdsets()]);
        }
    }
});

const pageSelect = new SearchableSelect(document.getElementById('page-search-select'), {
    onChange: async (value, data) => {
        selectedPage = { id: value };
        localStorage.setItem('pageId', value);
        if (typeof renderLaunchReview === 'function') {
            renderLaunchReview();
        }
        await autoSaveSelection();
    }
});

const templateSelect = new SearchableSelect(document.getElementById('template-search-select'), {
    onChange: async (value, data) => {
        selectedTemplate = value;
        localStorage.setItem('templateAdId', value);
        if (typeof renderLaunchReview === 'function') {
            renderLaunchReview();
        }

        // Auto-detect and select page from template's actor_id
        await handleTemplatePageSelection(data);
    }
});

const adsetSelect = new SearchableSelect(document.getElementById('adset-search-select'), {
    onChange: (value, data) => {
        selectedAdset = value;
        localStorage.setItem('adSetId', value);
        if (typeof renderLaunchReview === 'function') {
            renderLaunchReview();
        }
    }
});

// Create forms (ad set/campaign creation) are now in create-forms.js

// DOM Elements
const loginSection = document.getElementById('login-section');
const appSection = document.getElementById('app-section');
const appHeader = document.getElementById('app-header');
const settingsSection = document.getElementById('settings-section');
const uploadSection = document.getElementById('upload-section');
const queueView = document.getElementById('queue-view');
const queueItems = document.getElementById('queue-items');
const commercialSection = document.getElementById('commercial-section');
// dropZone, fileInput, clearQueueBtn, clearResultsBtn are now in upload-handler.js

const ATLAS_BROWSER_API_VERSION = '2026-07-15-commercial-v1';
let atlasCsrfToken = null;
let productInitializationPromise = null;

function hasCapability(authStatus, capability) {
    return authStatus?.workspace?.capabilities?.[capability] === true;
}

async function mutationFetch(url, { method = 'POST', body = null, headers = {} } = {}) {
    const requestHeaders = { 'Accept': 'application/json', ...headers };
    requestHeaders['X-Atlas-Client-Version'] = ATLAS_BROWSER_API_VERSION;
    if (atlasCsrfToken) requestHeaders['X-CSRF-Token'] = atlasCsrfToken;

    let requestBody = body;
    if (body !== null && !(body instanceof FormData)) {
        requestHeaders['Content-Type'] = 'application/json';
        requestBody = JSON.stringify(body);
    }

    return fetch(url, {
        method,
        headers: requestHeaders,
        body: requestBody,
        credentials: 'same-origin',
    });
}

async function apiMutation(url, options = {}) {
    const response = await mutationFetch(url, options);
    const data = await response.json().catch(() => ({}));
    return { response, data };
}

// Initialize
async function init() {
    await checkAuthStatus();
}

async function checkAuthStatus() {
    const loadingSection = document.getElementById('loading-section');
    const isLoginPage = window.location.pathname === '/login';

    try {
        const response = await fetch('/api/meta/status', {
            credentials: 'same-origin',
            cache: 'no-store',
        });
        if (!response.ok) throw new Error(`Auth status failed (${response.status})`);
        const data = await response.json();
        atlasCsrfToken = typeof data.csrf_token === 'string' ? data.csrf_token : null;

        loadingSection?.classList.add('hidden');

        if (!data.authenticated) {
            appHeader?.classList.add('hidden');
            commercialSection?.classList.add('hidden');
            appSection?.classList.add('hidden');
            loginSection?.classList.remove('hidden');
            return;
        }

        if (isLoginPage) {
            window.location.href = '/';
            return;
        }

        loginSection?.classList.add('hidden');
        appHeader?.classList.remove('hidden');

        if (hasCapability(data, 'product_read')) {
            await initializeProduct(data);
            return;
        }

        let overrideState = null;
        renderCommercialState(data, { overrideState });
        if (typeof initWorkspaceAdmin === 'function') await initWorkspaceAdmin(data);
    } catch (error) {
        console.error('Error checking auth status:', error);
        loadingSection?.classList.add('hidden');
        loginSection?.classList.add('hidden');
        appSection?.classList.add('hidden');
        renderCommercialState(null, { overrideState: 'unavailable' });
    }
}

function renderCommercialState(authStatus, { overrideState = null } = {}) {
    const state = overrideState || authStatus?.workspace?.commercial_state || 'unavailable';
    const states = {
        unavailable: ['Workspace access unavailable', 'Atlas could not verify workspace access. Please retry or contact support.'],
    };
    const [title, message] = states[state] || states.unavailable;
    document.getElementById('commercial-state-title').textContent = title;
    document.getElementById('commercial-state-message').textContent = message;
    appSection?.classList.add('hidden');
    commercialSection?.classList.remove('hidden');
}


async function initializeProduct(data) {
    if (productInitializationPromise) return productInitializationPromise;
    productInitializationPromise = (async () => {
        commercialSection?.classList.add('hidden');
        appSection?.classList.remove('hidden');
        handleRoute(window.location.pathname);
        if (data.account_id) selectedAccount = data.account_id;

        // Google and all product loaders start only after the named capability.
        const loadPromises = [checkGoogleAuthStatus(), loadAccounts(), loadPages(data.account_id || null)];
        if (typeof initWorkspaceAdmin === 'function') loadPromises.push(initWorkspaceAdmin(data));
        if (data.account_id) loadPromises.push(loadAdsAndAdsets());
        await Promise.all(loadPromises);
        loadUploadHistory();
        if (data.account_id) accountSelect.setValue(data.account_id);
        if (selectedAccount && selectedPage?.id) await autoSaveSelection();
    })();
    return productInitializationPromise;
}

// Data loading functions (loadAccounts, loadPages, loadAdsAndAdsets, etc.) are now in data-loaders.js

// Upload handlers (drag/drop, file handling, upload functions) are now in upload-handler.js
// Preview Modal functions are in preview-modal.js
// Queue rendering functions are now in queue.js

// Every shell has a logout control; all share the same CSRF-protected action.
document.querySelectorAll('.logout-btn').forEach(button => {
    button.addEventListener('click', async () => {
        const { response } = await apiMutation('/api/meta/logout');
        if (response.ok) window.location.href = '/login';
    });
});

// Add page by ID modal handlers
const addPageModal = document.getElementById('add-page-modal');
const pageIdInput = document.getElementById('page-id-input');
const pageIdError = document.getElementById('page-id-error');
const confirmPageBtn = document.getElementById('confirm-page-modal');

function openAddPageModal() {
    addPageModal.classList.remove('hidden');
    pageIdInput.value = '';
    pageIdError.classList.add('hidden');
    pageIdInput.focus();
}

function closeAddPageModal() {
    addPageModal.classList.add('hidden');
    pageIdInput.value = '';
    pageIdError.classList.add('hidden');
}

document.getElementById('add-page-by-id-btn')?.addEventListener('click', openAddPageModal);
document.getElementById('close-page-modal')?.addEventListener('click', closeAddPageModal);
document.getElementById('cancel-page-modal')?.addEventListener('click', closeAddPageModal);

// Change page button (on page confirmation section)
document.getElementById('change-page-btn')?.addEventListener('click', handleChangePageClick);

// Close on backdrop click
addPageModal?.addEventListener('click', (e) => {
    if (e.target === addPageModal) closeAddPageModal();
});

// Handle Enter key in input
pageIdInput?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') confirmPageBtn?.click();
});

confirmPageBtn?.addEventListener('click', async () => {
    const pageId = pageIdInput.value.trim();
    if (!pageId) {
        pageIdError.textContent = 'Please enter a Page ID';
        pageIdError.classList.remove('hidden');
        return;
    }

    // Validate it's numeric
    if (!/^\d+$/.test(pageId)) {
        pageIdError.textContent = 'Page ID should be numeric';
        pageIdError.classList.remove('hidden');
        return;
    }

    confirmPageBtn.disabled = true;
    confirmPageBtn.textContent = 'Adding...';
    pageIdError.classList.add('hidden');

    try {
        const acctId = selectedAccount || '';
        const priorPage = selectedPage;
        const url = `/api/meta/page/${encodeURIComponent(pageId)}` +
                    (acctId ? `?account_id=${encodeURIComponent(acctId)}` : '');
        const response = await fetch(url);
        const data = await response.json();
        if (selectedAccount !== acctId || selectedPage !== priorPage) {
            pageIdError.textContent = 'Selection changed while adding this Page. Please try again.';
            pageIdError.classList.remove('hidden');
            return;
        }

        if (!response.ok) {
            pageIdError.textContent = data.detail || 'Could not find page';
            pageIdError.classList.remove('hidden');
            return;
        }

        const page = data.page;
        if (!page) {
            pageIdError.textContent = 'Page not found or you don\'t have access';
            pageIdError.classList.remove('hidden');
            return;
        }

        // Add to pages array if not already there
        if (!pages.some(p => p.id === page.id)) {
            pages.push(page);
        }

        // Update the dropdown
        const options = pages.map(p => ({
            value: p.id,
            label: p.name,
            subtitle: p.id,
            data: p
        }));
        pageSelect.setOptions(options);

        // Auto-select the newly added page
        pageSelect.setValue(page.id);
        selectedPage = { id: page.id };
        localStorage.setItem('pageId', page.id);
        if (!await autoSaveSelection()) {
            pageIdError.textContent = 'Could not select this Page. Please try again.';
            pageIdError.classList.remove('hidden');
            return;
        }

        if (typeof renderLaunchReview === 'function') renderLaunchReview();
        closeAddPageModal();
    } catch (error) {
        console.error('Error adding page:', error);
        pageIdError.textContent = 'Failed to add page. Please try again.';
        pageIdError.classList.remove('hidden');
    } finally {
        confirmPageBtn.disabled = false;
        confirmPageBtn.textContent = 'Add Page';
    }
});

// URL params handling
const urlParams = new URLSearchParams(window.location.search);
if (urlParams.get('authenticated') === 'true') {
    window.history.replaceState({}, document.title, '/');
}
if (urlParams.get('error')) {
    showToast('Authentication failed: ' + urlParams.get('error'), 'error');
    window.history.replaceState({}, document.title, '/');
}
// Google OAuth callback is handled in checkGoogleAuthStatus() which auto-opens the folder browser
if (urlParams.get('google_error')) {
    // Only show error if not already connected (avoid showing stale errors)
    const alreadyConnected = document.getElementById('drive-connected')?.classList.contains('hidden') === false;
    if (urlParams.get('google_error') === 'retry_consent') {
        showToast('Google did not grant offline access. Reconnect Drive and approve access to try again.', 'error');
    } else if (!alreadyConnected) {
        console.warn('Google auth error:', urlParams.get('google_error'));
        // Don't show alert - just log it. User can retry.
    }
    window.history.replaceState({}, document.title, '/');
}
