// ============================================
// Queue Management Module
// ============================================
// Handles queue rendering, tab switching, selection, and status display.
//
// Dependencies:
// - Atlas.state (uploadQueue, activeQueueTab, queueSelectedIndices)
// - isDynamicAdMode(), updateCombinationCount() from dynamic-ad-mode.js
// - openPreviewModal() from preview-modal.js (called via inline onclick)

// ============================================
// Queue Tab Functions
// ============================================
function switchQueueTab(tab) {
    activeQueueTab = tab;

    // Update tab button styles
    const queueTabBtn = document.getElementById('queue-tab-btn');
    const resultsTabBtn = document.getElementById('results-tab-btn');

    if (tab === 'queue') {
        queueTabBtn.classList.add('active');
        queueTabBtn.classList.remove('text-gray-500');
        queueTabBtn.classList.add('text-blue-600', 'border-blue-600');
        resultsTabBtn.classList.remove('active', 'text-blue-600', 'border-blue-600');
        resultsTabBtn.classList.add('text-gray-500', 'border-transparent');
    } else {
        resultsTabBtn.classList.add('active');
        resultsTabBtn.classList.remove('text-gray-500');
        resultsTabBtn.classList.add('text-blue-600', 'border-blue-600');
        queueTabBtn.classList.remove('active', 'text-blue-600', 'border-blue-600');
        queueTabBtn.classList.add('text-gray-500', 'border-transparent');
    }

    // Update button visibility
    const uploadBtn = document.getElementById('upload-all-btn');
    const clearQueueBtn = document.getElementById('clear-queue-btn');
    const clearResultsBtn = document.getElementById('clear-results-btn');

    if (typeof renderLaunchReview === 'function') {
        renderLaunchReview();
    }

    if (tab === 'queue') {
        uploadBtn.classList.remove('hidden');
        clearQueueBtn.classList.remove('hidden');
        clearResultsBtn.classList.add('hidden');
    } else {
        uploadBtn.classList.add('hidden');
        clearQueueBtn.classList.add('hidden');
        clearResultsBtn.classList.remove('hidden');
    }

    renderQueueItems();
}

function getQueuedItems() {
    return uploadQueue.filter(item => item.status === 'queued' || item.status === 'uploading');
}

function getResultItems() {
    return uploadQueue.filter(item => item.status === 'success' || item.status === 'failed' || item.status === 'skipped');
}

function updateQueueTabBadges() {
    const queueCount = getQueuedItems().length;
    const resultsCount = getResultItems().length;

    const queueBadge = document.getElementById('queue-tab-badge');
    const resultsBadge = document.getElementById('results-tab-badge');

    if (queueBadge) {
        queueBadge.textContent = queueCount;
        queueBadge.className = queueCount > 0
            ? 'ml-1.5 bg-blue-100 text-blue-800 text-xs font-medium px-1.5 py-0.5 rounded-full'
            : 'ml-1.5 bg-gray-100 text-gray-600 text-xs font-medium px-1.5 py-0.5 rounded-full';
    }

    if (resultsBadge) {
        resultsBadge.textContent = resultsCount;
        resultsBadge.className = resultsCount > 0
            ? 'ml-1.5 bg-green-100 text-green-800 text-xs font-medium px-1.5 py-0.5 rounded-full'
            : 'ml-1.5 bg-gray-100 text-gray-600 text-xs font-medium px-1.5 py-0.5 rounded-full';
    }
}

// ============================================
// URL Routing
// ============================================
function navigateTo(path, replace = false) {
    if (replace) {
        history.replaceState({ path }, '', path);
    } else {
        history.pushState({ path }, '', path);
    }
    handleRoute(path);
}

function handleRoute(path) {
    // Normalize path
    path = path || window.location.pathname;

    switch (path) {
        case '/launches':
            showLaunchHistoryView(false);
            break;
        case '/queue':
            showQueueView(false);
            break;
        case '/settings':
        case '/upload':
        case '/':
        default:
            showSettingsView(false);
            break;
    }
}

// Handle browser back/forward
window.addEventListener('popstate', (e) => {
    handleRoute(e.state?.path || window.location.pathname);
});

// ============================================
// View Switching
// ============================================
function showQueueView(updateUrl = true) {
    document.getElementById('settings-view').classList.add('hidden');
    document.getElementById('queue-view').classList.remove('hidden');
    document.getElementById('launch-history-view')?.classList.add('hidden');
    if (typeof setLaunchHistoryNavActive === 'function') {
        setLaunchHistoryNavActive(false);
    }
    updateQueueIndicator();
    if (updateUrl && window.location.pathname !== '/queue') {
        navigateTo('/queue');
    }
}

function showSettingsView(updateUrl = true) {
    document.getElementById('settings-view').classList.remove('hidden');
    document.getElementById('queue-view').classList.add('hidden');
    document.getElementById('launch-history-view')?.classList.add('hidden');
    if (typeof setLaunchHistoryNavActive === 'function') {
        setLaunchHistoryNavActive(false);
    }
    updateQueueIndicator();
    if (updateUrl && window.location.pathname !== '/' && window.location.pathname !== '/upload' && window.location.pathname !== '/settings') {
        navigateTo('/');
    }
}

// ============================================
// Queue Indicator (on home page)
// ============================================
function updateQueueIndicator() {
    const indicator = document.getElementById('queue-indicator');
    const text = document.getElementById('queue-indicator-text');
    if (!indicator || !text) return;

    // Count items that are queued (not yet uploaded)
    const queuedCount = uploadQueue.filter(item => item.status === 'queued').length;

    // Hide indicator if queue view is already visible or no items queued
    const queueViewVisible = !document.getElementById('queue-view')?.classList.contains('hidden');
    if (queuedCount > 0 && !queueViewVisible) {
        text.textContent = `${queuedCount} item${queuedCount !== 1 ? 's' : ''} in queue`;
        indicator.classList.remove('hidden');
    } else {
        indicator.classList.add('hidden');
    }
}

// ============================================
// Queue Badge
// ============================================
function updateQueueBadge() {
    const badge = document.getElementById('queue-count-badge');
    if (badge) {
        badge.textContent = uploadQueue.length;
        badge.style.display = uploadQueue.length > 0 ? 'inline' : 'none';
    }
}

// ============================================
// Queue Rendering
// ============================================
function renderQueue() {
    updateQueueBadge();
    updateQueueTabBadges();
    updateQueueIndicator();
    if (typeof renderLaunchReview === 'function') {
        renderLaunchReview();
    }

    if (uploadQueue.length === 0) {
        showSettingsView();
        queueSelectedIndices.clear();
        activeQueueTab = 'queue'; // Reset to queue tab
        return;
    }

    // Show queue view when items exist
    showQueueView();

    // Update upload button state based on queued items
    const uploadBtn = document.getElementById('upload-all-btn');
    const hasQueuedItems = uploadQueue.some(item => item.status === 'queued');
    if (uploadBtn && !uploadBtn.textContent.includes('Uploading') && !uploadBtn.textContent.includes('Downloading')) {
        if (hasQueuedItems) {
            uploadBtn.disabled = false;
            uploadBtn.textContent = 'Upload All';
            uploadBtn.className = 'btn-primary bg-green-600 text-white px-4 py-2 rounded-lg font-semibold hover:bg-green-700 text-sm';
        } else {
            uploadBtn.disabled = true;
            uploadBtn.textContent = 'All Uploaded';
            uploadBtn.className = 'bg-gray-300 text-gray-500 px-4 py-2 rounded-lg font-semibold cursor-not-allowed text-sm';
        }
    }

    // Update button/tab visibility based on active tab
    switchQueueTab(activeQueueTab);

    renderQueueItems();

    updateQueueSelectionUI();

    // Update dynamic ad combination count if in dynamic mode
    if (isDynamicAdMode()) {
        updateCombinationCount();
    }
}

function escapeHtmlForQueue(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
}

function renderQueueItems() {
    const queueItemsEl = document.getElementById('queue-items');
    const emptyState = document.getElementById('results-empty-state');

    // Get items based on active tab
    const itemsToRender = activeQueueTab === 'queue' ? getQueuedItems() : getResultItems();

    // Handle empty state for Results tab
    if (activeQueueTab === 'results' && itemsToRender.length === 0) {
        queueItemsEl.classList.add('hidden');
        emptyState.classList.remove('hidden');
        return;
    } else {
        queueItemsEl.classList.remove('hidden');
        emptyState.classList.add('hidden');
    }

    // Get status-specific class for background tint
    function getStatusClass(status) {
        const classes = {
            'success': 'queue-item-success',
            'failed': 'queue-item-failed',
            'uploading': 'queue-item-uploading',
            'skipped': 'queue-item-skipped'
        };
        return classes[status] || '';
    }

    // Render items (need original indices for actions)
    queueItemsEl.innerHTML = uploadQueue.map((item, index) => {
        // Filter based on active tab
        if (activeQueueTab === 'queue' && item.status !== 'queued' && item.status !== 'uploading') return '';
        if (activeQueueTab === 'results' && item.status !== 'success' && item.status !== 'failed' && item.status !== 'skipped') return '';

        const statusClass = getStatusClass(item.status);

        return `
        <div class="queue-item flex items-center p-3 bg-gray-50 rounded-lg ${statusClass}">
            <!-- Checkbox for selection (only for queued items) -->
            ${item.status === 'queued' ? `
                <div class="mr-3 flex-shrink-0">
                    <input type="checkbox" class="w-4 h-4 rounded border-gray-300 text-blue-600 focus:ring-blue-500 cursor-pointer"
                           ${queueSelectedIndices.has(index) ? 'checked' : ''}
                           onchange="toggleQueueItemSelection(${index}, this.checked)">
                </div>
            ` : '<div class="w-6 mr-3 flex-shrink-0"></div>'}
            <!-- Larger Thumbnail (64x64) with hover preview -->
            <div class="w-16 h-16 flex-shrink-0 mr-4 ${item.thumbnailUrl ? 'queue-thumbnail queue-thumbnail-lg' : ''}" ${item.thumbnailUrl ? `onclick="openPreviewModal(${index})"` : ''}>
                ${item.thumbnailUrl
                    ? (item.type === 'image' || item.source === 'google_drive'
                        ? `<img src="${escapeHtmlForQueue(item.thumbnailUrl)}" class="w-16 h-16 object-cover rounded-md shadow-sm" alt="${escapeHtmlForQueue(item.name)}">`
                        : `<video src="${escapeHtmlForQueue(item.thumbnailUrl)}" class="w-16 h-16 object-cover rounded-md shadow-sm"></video>`)
                    : `<div class="w-16 h-16 bg-gray-200 rounded-md flex items-center justify-center">
                        <svg class="w-6 h-6 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H4a2 2 0 00-2 2v12a2 2 0 002 2z"/>
                        </svg>
                      </div>`
                }
                ${item.thumbnailUrl ? `
                    <div class="queue-thumbnail-overlay">
                        <svg class="queue-thumbnail-expand" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0zM10 7v3m0 0v3m0-3h3m-3 0H7"/>
                        </svg>
                    </div>
                ` : ''}
            </div>
            <!-- File info -->
            <div class="flex-1 min-w-0">
                <p class="text-sm font-medium text-gray-800 truncate" title="${escapeHtmlForQueue(item.fullPath || item.name)}">${escapeHtmlForQueue(item.name)}</p>
                ${item.fullPath && item.fullPath !== item.name ? `<p class="text-xs text-gray-400 truncate" title="${escapeHtmlForQueue(item.fullPath)}">${escapeHtmlForQueue(item.fullPath.substring(0, item.fullPath.lastIndexOf('/')) || 'My Drive')}</p>` : ''}
                ${item.launchMatrixAdName ? `
                    <p class="text-xs text-green-700 truncate mt-0.5" title="${escapeHtmlForQueue(item.launchMatrixAdName)}">
                        CSV ad name: ${escapeHtmlForQueue(item.launchMatrixAdName)}
                    </p>
                ` : ''}
                <div class="flex items-center space-x-2 text-xs mt-1">
                    <span class="px-1.5 py-0.5 rounded ${item.type === 'image' ? 'bg-purple-100 text-purple-700' : 'bg-blue-100 text-blue-700'}">${escapeHtmlForQueue(item.type)}</span>
                    ${getStatusBadge(item.status)}
                    ${item.launchMatrixAdName ? '<span class="px-1.5 py-0.5 rounded bg-green-100 text-green-700">CSV name</span>' : ''}
                </div>
                <!-- Inline error message for failed items (so users see WHY, not just "Failed") -->
                ${item.status === 'failed' && item.error ? `
                    <p class="text-xs text-red-600 mt-1.5 leading-snug break-words" title="${escapeHtmlForQueue(item.error)}">
                        ${escapeHtmlForQueue(item.error)}
                    </p>
                ` : ''}
                <!-- Inline note for skipped items -->
                ${item.status === 'skipped' && item.error ? `
                    <p class="text-xs text-amber-600 mt-1.5 leading-snug break-words" title="${escapeHtmlForQueue(item.error)}">
                        ${escapeHtmlForQueue(item.error)}
                    </p>
                ` : ''}
                <!-- Progress bar for uploading items -->
                ${item.status === 'uploading' ? `
                    <div class="upload-progress upload-progress-indeterminate mt-2">
                        <div class="upload-progress-bar"></div>
                    </div>
                ` : ''}
            </div>
            <!-- Status icon for completed items -->
            ${item.status === 'success' ? `
                <div class="ml-3 flex-shrink-0 upload-success-icon">
                    <svg class="w-6 h-6 text-green-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/>
                    </svg>
                </div>
            ` : ''}
            ${item.status === 'failed' ? `
                <div class="ml-3 flex-shrink-0" title="${escapeHtmlForQueue(item.error || 'Upload failed')}">
                    <svg class="w-6 h-6 text-red-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z"/>
                    </svg>
                </div>
            ` : ''}
            <!-- Remove button (only for queued items) -->
            ${item.status === 'queued' ? `
                <button onclick="removeFromQueue(${index})" class="ml-3 p-1.5 text-gray-400 hover:text-red-500 hover:bg-red-50 rounded-lg transition flex-shrink-0" title="Remove">
                    <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
                    </svg>
                </button>
            ` : ''}
        </div>
    `}).join('');

    // Offer Dynamic Ad mode when 2+ files are queued without changing the
    // user's selected upload mode. Defined in dynamic-ad-mode.js.
    if (typeof maybeSuggestDynamicAd === 'function') {
        maybeSuggestDynamicAd();
    }
}

// ============================================
// Queue Selection
// ============================================
function toggleQueueItemSelection(index, checked) {
    if (checked) {
        queueSelectedIndices.add(index);
    } else {
        queueSelectedIndices.delete(index);
    }
    updateQueueSelectionUI();
}

function updateQueueSelectionUI() {
    updateQueueBadge();
    if (typeof renderLaunchReview === 'function') {
        renderLaunchReview();
    }
    // Update upload button text if items are selected
    const uploadBtn = document.getElementById('upload-all-btn');
    if (uploadBtn && !uploadBtn.disabled) {
        const selectedCount = queueSelectedIndices.size;
        if (selectedCount > 0) {
            uploadBtn.textContent = `Upload ${selectedCount} Selected`;
        } else {
            uploadBtn.textContent = 'Upload All';
        }
    }
}

function removeFromQueue(index) {
    uploadQueue.splice(index, 1);
    queueSelectedIndices.delete(index);
    // Adjust remaining selected indices
    const newSelected = new Set();
    queueSelectedIndices.forEach(i => {
        if (i > index) newSelected.add(i - 1);
        else newSelected.add(i);
    });
    queueSelectedIndices = newSelected;
    renderQueue();
}

// ============================================
// Status Badge Helper
// ============================================
function getStatusBadge(status) {
    const badges = {
        'queued': '<span class="px-2 py-0.5 rounded-full text-xs font-medium bg-gray-100 text-gray-600">Ready</span>',
        'uploading': '<span class="px-2 py-0.5 rounded-full text-xs font-medium bg-blue-100 text-blue-700 animate-pulse">Uploading...</span>',
        'success': '<span class="px-2 py-0.5 rounded-full text-xs font-medium bg-green-100 text-green-700">Uploaded</span>',
        'failed': '<span class="px-2 py-0.5 rounded-full text-xs font-medium bg-red-100 text-red-700">Failed</span>',
        'skipped': '<span class="px-2 py-0.5 rounded-full text-xs font-medium bg-orange-100 text-orange-700">Skipped</span>'
    };
    return badges[status] || badges['queued'];
}
