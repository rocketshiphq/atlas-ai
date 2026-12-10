// ============================================
// Launch History UI
// ============================================
// Read-only frontend for the backend launch history APIs.

const LAUNCH_HISTORY_LIMIT = 30;

const launchHistoryState = {
    launches: [],
    listLoaded: false,
    selectedLaunchId: null,
    returnFocusId: null
};

function showLaunchHistoryView(updateUrl = true) {
    if (updateUrl && window.location.pathname !== '/launches') {
        navigateTo('/launches');
        return;
    }

    document.getElementById('settings-view')?.classList.add('hidden');
    document.getElementById('queue-view')?.classList.add('hidden');
    document.getElementById('launch-history-view')?.classList.remove('hidden');
    setLaunchHistoryNavActive(true);
    updateQueueIndicator();
    showLaunchHistoryList({ loadIfNeeded: true });
    focusLaunchHistoryElement('launch-history-title');
}

function showLaunchHistoryList(options = {}) {
    document.getElementById('launch-history-detail-view')?.classList.add('hidden');
    document.getElementById('launch-history-list-view')?.classList.remove('hidden');
    launchHistoryState.selectedLaunchId = null;

    const exportLink = document.getElementById('launch-history-export-link');
    if (exportLink) {
        exportLink.href = '#';
        exportLink.classList.add('hidden');
    }

    if (options.loadIfNeeded && !launchHistoryState.listLoaded) {
        loadLaunchHistoryList();
    }

    if (options.focusReturn) {
        focusLaunchHistoryElement(launchHistoryState.returnFocusId || 'launch-history-title');
    }
}

function setLaunchHistoryNavActive(active) {
    const button = document.getElementById('launch-history-nav-btn');
    setLaunchHistoryLayout(active);
    if (!button) return;

    if (active) {
        button.className = 'text-sm flex items-center gap-2 px-3 py-2 rounded-lg bg-blue-50 text-blue-700 border border-blue-100 transition';
        button.setAttribute('aria-current', 'page');
    } else {
        button.className = 'text-sm text-gray-500 flex items-center gap-2 px-3 py-2 rounded-lg hover:bg-blue-50 hover:text-blue-700 transition';
        button.removeAttribute('aria-current');
    }
}

function setLaunchHistoryLayout(active) {
    document.getElementById('main-container')?.classList.toggle('launch-history-layout', Boolean(active));
}

async function refreshLaunchHistory() {
    launchHistoryState.listLoaded = false;
    await loadLaunchHistoryList();
}

async function loadLaunchHistoryList() {
    const container = document.getElementById('launch-history-list');
    if (!container) return;

    clearLaunchHistoryMessage();
    renderLaunchHistoryLoading();
    setLaunchHistoryRefreshDisabled(true);
    setLaunchHistoryRegionBusy('launch-history-list', true);

    try {
        const response = await fetch(`/api/launches?limit=${LAUNCH_HISTORY_LIMIT}`);
        const data = await readLaunchHistoryJson(response);

        if (response.status === 503) {
            launchHistoryState.launches = [];
            launchHistoryState.listLoaded = false;
            renderLaunchHistoryInfo(data.detail || 'Launch history storage is not configured yet.');
            return;
        }

        if (!response.ok) {
            throw new Error(data.detail || `Launch history failed with status ${response.status}`);
        }

        launchHistoryState.launches = Array.isArray(data.launches) ? data.launches : [];
        launchHistoryState.listLoaded = true;
        renderLaunchHistoryRows(launchHistoryState.launches);
    } catch (error) {
        launchHistoryState.listLoaded = false;
        renderLaunchHistoryError(error.message || 'Could not load launch history.');
    } finally {
        setLaunchHistoryRefreshDisabled(false);
        setLaunchHistoryRegionBusy('launch-history-list', false);
    }
}

async function loadLaunchHistoryDetail(launchId, options = {}) {
    if (!launchId) return;

    launchHistoryState.selectedLaunchId = launchId;
    launchHistoryState.returnFocusId = options.returnFocusId || launchHistoryState.returnFocusId;
    document.getElementById('launch-history-list-view')?.classList.add('hidden');
    document.getElementById('launch-history-detail-view')?.classList.remove('hidden');
    renderLaunchHistoryDetailLoading();
    setLaunchHistoryRegionBusy('launch-history-detail', true);
    focusLaunchHistoryElement('launch-history-detail');

    const exportLink = document.getElementById('launch-history-export-link');
    if (exportLink) {
        exportLink.href = `/api/launches/${encodeURIComponent(launchId)}/export.csv`;
        exportLink.classList.remove('hidden');
    }

    try {
        const launchResponse = await fetch(`/api/launches/${encodeURIComponent(launchId)}`);
        const launchData = await readLaunchHistoryJson(launchResponse);

        if (launchResponse.status === 404) {
            showLaunchHistoryList({ loadIfNeeded: false, focusReturn: true });
            renderLaunchHistoryMessage('warning', 'Launch not found. The list may be out of date. Refresh the list.');
            return;
        }

        if (!launchResponse.ok) {
            throw new Error(launchData.detail || `Launch detail failed with status ${launchResponse.status}`);
        }

        const itemsResponse = await fetch(`/api/launches/${encodeURIComponent(launchId)}/items`);
        const itemsData = await readLaunchHistoryJson(itemsResponse);

        if (itemsResponse.status === 404) {
            showLaunchHistoryList({ loadIfNeeded: false, focusReturn: true });
            renderLaunchHistoryMessage('warning', 'Launch not found. The list may be out of date. Refresh the list.');
            return;
        }

        if (!itemsResponse.ok) {
            throw new Error(itemsData.detail || `Launch items failed with status ${itemsResponse.status}`);
        }

        renderLaunchHistoryDetail(launchData.launch || {}, Array.isArray(itemsData.items) ? itemsData.items : []);
    } catch (error) {
        renderLaunchHistoryDetailError(error.message || 'Could not load launch detail.');
    } finally {
        setLaunchHistoryRegionBusy('launch-history-detail', false);
    }
}

async function readLaunchHistoryJson(response) {
    try {
        return await response.json();
    } catch (error) {
        return {};
    }
}

function renderLaunchHistoryLoading() {
    const container = document.getElementById('launch-history-list');
    if (!container) return;

    container.innerHTML = [0, 1, 2].map(() => `
        <div class="border border-gray-100 rounded-lg p-4 bg-gray-50">
            <div class="flex items-start justify-between gap-3 mb-3">
                <div class="min-w-0 flex-1">
                    <div class="skeleton h-4 w-40 mb-2"></div>
                    <div class="skeleton h-3 w-56"></div>
                </div>
                <div class="skeleton h-7 w-16 rounded-lg"></div>
            </div>
            <div class="flex gap-2">
                <div class="skeleton h-6 w-16 rounded-full"></div>
                <div class="skeleton h-6 w-16 rounded-full"></div>
                <div class="skeleton h-6 w-16 rounded-full"></div>
            </div>
        </div>
    `).join('');
}

function renderLaunchHistoryRows(launches) {
    const container = document.getElementById('launch-history-list');
    if (!container) return;

    if (!launches.length) {
        container.innerHTML = `
            <div class="text-center py-12 border border-gray-100 rounded-lg bg-gray-50">
                <div class="w-14 h-14 mx-auto bg-white rounded-full flex items-center justify-center mb-4 border border-gray-200">
                    <svg class="w-7 h-7 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/>
                    </svg>
                </div>
                <p class="text-gray-700 font-medium">No launches recorded yet</p>
                <p class="text-gray-500 text-sm mt-1">Completed launch records will appear here once storage is configured and uploads run.</p>
            </div>
        `;
        return;
    }

    container.innerHTML = launches.map(renderLaunchHistoryRow).join('');
    container.querySelectorAll('[data-launch-history-view]').forEach(button => {
        button.addEventListener('click', () => loadLaunchHistoryDetail(button.dataset.launchHistoryView, { returnFocusId: button.id }));
    });
}

function renderLaunchHistoryRow(launch) {
    const counts = normalizeLaunchCounts(launch.counts);
    const status = statusText(launch.status);
    const accountLabel = identityLabel(launch.account, 'Unknown account');
    const adsetLabel = identityLabel(launch.adset, 'Not recorded');
    const templateLabel = identityLabel(launch.template, 'Not recorded');
    const created = formatLaunchTime(launch.created_at);
    const message = launch.error_summary || launch.warning_summary;
    const messageTone = launch.error_summary ? 'text-red-600' : 'text-amber-700';

    return `
        <div class="border border-gray-100 rounded-lg p-4 bg-white hover:bg-gray-50 transition">
            <div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3">
                <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-2 mb-1">
                        <h3 class="text-sm font-semibold text-gray-800 truncate max-w-full" title="${escapeAttr(accountLabel)}">${escapeHtml(accountLabel)}</h3>
                        ${statusBadge(status)}
                    </div>
                    <p class="text-xs text-gray-500">${escapeHtml(formatModeLabel(launch.mode))} - ${escapeHtml(created)}</p>
                    <p class="text-xs text-gray-500 truncate mt-1" title="${escapeAttr(adsetLabel)}">Ad set: ${escapeHtml(adsetLabel)}</p>
                    <p class="text-xs text-gray-500 truncate" title="${escapeAttr(templateLabel)}">Template: ${escapeHtml(templateLabel)}</p>
                </div>
                <button type="button" id="${escapeAttr(launchHistoryViewButtonId(launch.id || ''))}" data-launch-history-view="${escapeAttr(launch.id || '')}" class="btn-secondary bg-gray-100 text-gray-700 px-3 py-2 rounded-lg font-semibold hover:bg-gray-200 text-sm self-start">
                    View details
                </button>
            </div>
            <div class="flex flex-wrap gap-2 mt-3">
                ${countChip('Total', counts.total, 'gray')}
                ${countChip('Succeeded', counts.succeeded, 'green')}
                ${countChip('Failed', counts.failed, 'red')}
                ${countChip('Skipped', counts.skipped, 'amber')}
            </div>
            ${message ? `<p class="text-xs ${messageTone} mt-3 leading-snug break-words">${escapeHtml(truncateText(message, 180))}</p>` : ''}
        </div>
    `;
}

function renderLaunchHistoryInfo(message) {
    const container = document.getElementById('launch-history-list');
    if (!container) return;

    container.innerHTML = `
        <div class="p-4 border border-blue-100 bg-blue-50 rounded-lg">
            <div class="flex items-start gap-3">
                <svg class="w-5 h-5 text-blue-600 flex-shrink-0 mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
                </svg>
                <div>
                    <p class="text-sm font-medium text-blue-800">${escapeHtml(message)}</p>
                    <p class="text-xs text-blue-700 mt-1">Uploads continue to work. Configure launch history storage to populate this view.</p>
                </div>
            </div>
        </div>
    `;
}

function renderLaunchHistoryError(message) {
    const container = document.getElementById('launch-history-list');
    if (!container) return;

    container.innerHTML = `
        <div class="p-4 border border-red-100 bg-red-50 rounded-lg">
            <p class="text-sm font-medium text-red-800">${escapeHtml(message)}</p>
            <button type="button" onclick="refreshLaunchHistory()" class="mt-3 btn-secondary bg-white text-red-700 px-3 py-2 rounded-lg font-semibold hover:bg-red-100 text-sm">
                Retry
            </button>
        </div>
    `;
}

function renderLaunchHistoryDetailLoading() {
    const container = document.getElementById('launch-history-detail');
    if (!container) return;

    container.innerHTML = `
        <div class="border border-gray-100 rounded-lg p-4 bg-gray-50">
            <div class="skeleton h-5 w-48 mb-3"></div>
            <div class="flex gap-2 mb-4">
                <div class="skeleton h-6 w-20 rounded-full"></div>
                <div class="skeleton h-6 w-20 rounded-full"></div>
            </div>
            <div class="skeleton h-20 w-full"></div>
        </div>
    `;
}

function renderLaunchHistoryDetail(launch, items) {
    const container = document.getElementById('launch-history-detail');
    if (!container) return;

    const counts = normalizeLaunchCounts(launch.counts);
    const recovery = getLaunchRecoverySummary(items);
    const accountLabel = identityLabel(launch.account, 'Unknown account');
    const status = statusText(launch.status);
    const completed = launch.completed_at ? formatLaunchDateTime(launch.completed_at) : 'Not recorded';
    const recoveryMessage = recovery.needsAttention > 0
        ? `${recovery.needsAttention} item${recovery.needsAttention === 1 ? ' needs' : 's need'} manual review. Export CSV for support or reconciliation.`
        : 'Recorded Meta IDs are available below and in CSV export.';

    container.innerHTML = `
        <div class="border border-gray-100 rounded-lg p-4 bg-white">
            <div class="flex flex-wrap items-start justify-between gap-3 mb-3">
                <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-2 mb-1">
                        <h2 class="text-lg font-semibold text-gray-800 truncate" title="${escapeAttr(accountLabel)}">${escapeHtml(accountLabel)}</h2>
                        ${statusBadge(status)}
                    </div>
                    <p class="text-xs text-gray-500">Created ${escapeHtml(formatLaunchDateTime(launch.created_at))}</p>
                    <p class="text-xs text-gray-500">Completed ${escapeHtml(completed)}</p>
                </div>
            </div>
            <div class="flex flex-wrap gap-2">
                ${countChip('Total', counts.total, 'gray')}
                ${countChip('Succeeded', counts.succeeded, 'green')}
                ${countChip('Failed', counts.failed, 'red')}
                ${countChip('Skipped', counts.skipped, 'amber')}
                ${countChip('Needs review', recovery.needsAttention, recovery.needsAttention > 0 ? 'amber' : 'gray')}
                ${countChip('Meta IDs recorded', `${recovery.withResultIds}/${items.length}`, 'gray')}
            </div>
            <p class="text-xs text-gray-600 mt-3 leading-snug break-words">${escapeHtml(recoveryMessage)}</p>
            ${launch.error_summary ? `<p class="text-xs text-red-600 mt-3 leading-snug break-words">${escapeHtml(launch.error_summary)}</p>` : ''}
            ${launch.warning_summary ? `<p class="text-xs text-amber-700 mt-3 leading-snug break-words">${escapeHtml(launch.warning_summary)}</p>` : ''}
        </div>
        ${renderLaunchContext(launch)}
        <div>
            <h3 class="text-sm font-semibold text-gray-700 mb-2">Items</h3>
            <div class="space-y-2">
                ${items.length ? items.map(renderLaunchItemRow).join('') : renderLaunchItemsEmpty()}
            </div>
        </div>
    `;
}

function renderLaunchContext(launch) {
    const fields = [
        ['Account', identityLabel(launch.account, 'Not recorded')],
        ['Page', identityLabel(launch.page, 'Not recorded')],
        ['Ad set', identityLabel(launch.adset, 'Not recorded')],
        ['Template', identityLabel(launch.template, 'Not recorded')]
    ];

    return `
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
            ${fields.map(([label, value]) => `
                <div class="border border-gray-100 rounded-lg p-3 bg-gray-50 min-w-0">
                    <p class="text-xs font-medium text-gray-500 uppercase">${escapeHtml(label)}</p>
                    <p class="text-sm text-gray-800 truncate mt-1" title="${escapeAttr(value)}">${escapeHtml(value)}</p>
                </div>
            `).join('')}
        </div>
    `;
}

function renderLaunchItemRow(item) {
    const planned = item.planned || {};
    const source = planned.source || {};
    const copy = planned.copy || {};
    const destination = planned.destination || {};
    const label = item.planned_ad_name || source.filename || item.id || `Row ${item.row_index ?? ''}`.trim();
    const status = statusText(item.status);
    const recovery = getLaunchItemRecoveryModel(item);
    const resultIds = getLaunchItemResultIds(item);
    const sourceParts = [
        source.filename || source.name,
        source.source_type ? formatModeLabel(source.source_type) : '',
        item.source_file_id || source.file_id ? `File ${item.source_file_id || source.file_id}` : ''
    ].filter(Boolean);
    const copyParts = [
        copy.headline ? `Headline: ${copy.headline}` : '',
        copy.primary_text ? `Text: ${copy.primary_text}` : '',
        destination.web_link ? `URL: ${destination.web_link}` : '',
        destination.cta_type ? `CTA: ${destination.cta_type}` : ''
    ].filter(Boolean);
    const rowTone = recovery.needsAttention
        ? 'border-amber-200 bg-amber-50'
        : 'border-gray-100 bg-white';

    return `
        <div class="border ${rowTone} rounded-lg p-3">
            <div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-2">
                        <p class="text-sm font-medium text-gray-800 truncate" title="${escapeAttr(label)}">${escapeHtml(label)}</p>
                        ${statusBadge(status)}
                    </div>
                    <p class="text-xs text-gray-500 mt-1">Row ${escapeHtml(item.row_index ?? 'Not recorded')}</p>
                </div>
            </div>
            ${sourceParts.length ? `<p class="text-xs text-gray-500 mt-1 leading-snug break-words">${escapeHtml(sourceParts.join(' - '))}</p>` : ''}
            ${resultIds.length ? renderLaunchItemResultIds(resultIds) : ''}
            ${renderLaunchItemRecovery(recovery)}
            ${item.error_message ? `<p class="text-xs text-red-600 mt-2 leading-snug break-words">${escapeHtml(item.error_message)}</p>` : ''}
            ${copyParts.length ? `<p class="text-xs text-gray-500 mt-2 leading-snug break-words">${escapeHtml(truncateText(copyParts.join(' - '), 220))}</p>` : ''}
        </div>
    `;
}

function getLaunchRecoverySummary(items) {
    const safeItems = Array.isArray(items) ? items : [];
    return safeItems.reduce((summary, item) => {
        const recovery = getLaunchItemRecoveryModel(item);
        summary.total += 1;
        if (recovery.needsAttention) summary.needsAttention += 1;
        if (recovery.status === 'succeeded') summary.succeeded += 1;
        if (recovery.status === 'failed') summary.failed += 1;
        if (recovery.status === 'skipped') summary.skipped += 1;
        if (getLaunchItemResultIds(item).length > 0) summary.withResultIds += 1;
        return summary;
    }, {
        total: 0,
        needsAttention: 0,
        succeeded: 0,
        failed: 0,
        skipped: 0,
        withResultIds: 0
    });
}

function getLaunchItemRecoveryModel(item) {
    const safeItem = item && typeof item === 'object' ? item : {};
    const runtime = safeItem.runtime && typeof safeItem.runtime === 'object' ? safeItem.runtime : {};
    const resultIds = getLaunchItemResultIds(safeItem);
    const status = statusText(safeItem.status || runtime.status).toLowerCase();
    const error = runtime.error && typeof runtime.error === 'object' ? runtime.error : {};
    const errorMessage = safeItem.error_message || error.message || '';
    const errorCode = error.code || error.error_code || '';
    const errorSubcode = error.subcode || error.error_subcode || '';
    const retryable = safeItem.retryable ?? runtime.retryable;
    const hasError = Boolean(errorMessage || errorCode || errorSubcode);
    const missingResultIds = status === 'succeeded' && resultIds.length === 0;
    const needsAttention = ['failed', 'skipped', 'canceled'].includes(status) || hasError || missingResultIds;
    const attempts = Number(runtime.attempt_count ?? runtime.attempts?.length ?? 0);

    return {
        status,
        statusLabel: formatLaunchStatusLabel(status),
        needsAttention,
        headline: launchRecoveryHeadline({ status, needsAttention, missingResultIds }),
        reason: formatLaunchRecoveryReason({
            status,
            errorMessage,
            errorCode,
            errorSubcode,
            missingResultIds,
            resultIds
        }),
        retrySignal: formatLaunchRetrySignal(retryable),
        attempts: Number.isFinite(attempts) && attempts > 0 ? attempts : null,
        lastAttempt: runtime.last_attempt_at ? formatLaunchDateTime(runtime.last_attempt_at) : '',
        nextRetry: runtime.next_retry_at ? formatLaunchDateTime(runtime.next_retry_at) : '',
        lineage: launchRecoveryLineage(safeItem),
        idempotencyKey: safeItem.idempotency_key || ''
    };
}

function launchRecoveryHeadline({ status, needsAttention, missingResultIds }) {
    if (missingResultIds) return 'Needs manual review';
    if (status === 'failed') return 'Needs manual review';
    if (status === 'skipped') return 'Skipped';
    if (status === 'canceled') return 'Canceled';
    if (needsAttention) return 'Needs manual review';
    if (status === 'succeeded') return 'Created';
    if (status === 'running') return 'Still running';
    return 'Recorded';
}

function formatLaunchRecoveryReason({ status, errorMessage, errorCode, errorSubcode, missingResultIds, resultIds }) {
    if (errorMessage || errorCode || errorSubcode) {
        const codeText = [errorCode, errorSubcode].filter(Boolean).join('/');
        const parts = [
            errorMessage ? truncateText(errorMessage, 220) : '',
            codeText ? `Meta error ${codeText}` : ''
        ].filter(Boolean);
        return parts.join(' - ');
    }

    if (missingResultIds) {
        return 'Succeeded, but no Meta IDs were recorded for this item.';
    }
    if (status === 'skipped') return 'Skipped during launch.';
    if (status === 'failed') return 'Recorded as failed; no error message was recorded.';
    if (status === 'succeeded') {
        return resultIds.length
            ? 'Created with recorded Meta IDs.'
            : 'Created; no additional recovery detail recorded.';
    }
    return 'No recovery issue recorded.';
}

function formatLaunchRetrySignal(value) {
    if (value === true) return 'Retry safety: recorded as retryable; this screen does not retry automatically.';
    if (value === false) return 'Retry safety: recorded as not retryable.';
    return 'Retry safety: not recorded.';
}

function launchRecoveryLineage(item) {
    const parts = [
        item.source_launch_id ? `Source launch ${item.source_launch_id}` : '',
        item.source_item_id ? `Source item ${item.source_item_id}` : ''
    ].filter(Boolean);
    return parts.join(' - ');
}

function renderLaunchItemRecovery(recovery) {
    const tone = recovery.needsAttention
        ? 'border-amber-200 bg-white/70 text-amber-900'
        : 'border-gray-100 bg-gray-50 text-gray-700';
    const meta = [
        recovery.attempts ? `${recovery.attempts} attempt${recovery.attempts === 1 ? '' : 's'}` : '',
        recovery.lastAttempt ? `Last attempt ${recovery.lastAttempt}` : '',
        recovery.nextRetry ? `Next retry marker ${recovery.nextRetry}` : '',
        recovery.lineage,
        recovery.idempotencyKey ? `Idempotency ${recovery.idempotencyKey}` : ''
    ].filter(Boolean);

    return `
        <div class="mt-2 rounded-md border ${tone} px-2 py-2 text-xs">
            <div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-1">
                <p class="font-medium">${escapeHtml(recovery.headline)}</p>
                <p class="text-[11px] opacity-80">${escapeHtml(recovery.statusLabel)}</p>
            </div>
            <p class="mt-1 leading-snug break-words">${escapeHtml(recovery.reason)}</p>
            <p class="mt-1 leading-snug break-words">${escapeHtml(recovery.retrySignal)}</p>
            ${meta.length ? `<p class="mt-1 text-[11px] opacity-80 leading-snug break-words">${escapeHtml(meta.join(' - '))}</p>` : ''}
        </div>
    `;
}

function countItemsWithResultIds(items) {
    return (Array.isArray(items) ? items : [])
        .filter(item => getLaunchItemResultIds(item).length > 0)
        .length;
}

function getLaunchItemResultIds(item) {
    const result = item?.result && typeof item.result === 'object' ? item.result : {};
    const seen = new Set();
    const ids = [];
    const addId = (label, value) => {
        const text = String(value == null ? '' : value).trim();
        if (!text || seen.has(text)) return;
        seen.add(text);
        ids.push({ label, value: text });
    };

    addId('Ad ID', item?.meta_ad_id);
    addId('Ad ID', result.ad_id);
    addId('Creative ID', result.creative_id);
    addId('Post ID', result.post_id);
    addId('Preview ID', result.preview_id);

    return ids;
}

function renderLaunchItemResultIds(ids) {
    return `
        <div class="mt-2 flex flex-wrap gap-1.5">
            ${ids.map(id => `
                <span class="inline-flex max-w-full items-start gap-1 rounded-md bg-gray-100 px-2 py-1 text-[11px] text-gray-600">
                    <span class="font-medium text-gray-700 flex-shrink-0">${escapeHtml(id.label)}</span>
                    <span class="break-all">${escapeHtml(id.value)}</span>
                </span>
            `).join('')}
        </div>
    `;
}

function renderLaunchItemsEmpty() {
    return `
        <div class="text-center py-8 border border-gray-100 rounded-lg bg-gray-50">
            <p class="text-gray-700 font-medium">No items recorded</p>
            <p class="text-gray-500 text-sm mt-1">This launch exists, but no item rows were recorded.</p>
        </div>
    `;
}

function renderLaunchHistoryDetailError(message) {
    const container = document.getElementById('launch-history-detail');
    if (!container) return;

    container.innerHTML = `
        <div class="p-4 border border-red-100 bg-red-50 rounded-lg">
            <p class="text-sm font-medium text-red-800">${escapeHtml(message)}</p>
            <button type="button" onclick="loadLaunchHistoryDetail('${escapeAttr(launchHistoryState.selectedLaunchId || '')}')" class="mt-3 btn-secondary bg-white text-red-700 px-3 py-2 rounded-lg font-semibold hover:bg-red-100 text-sm">
                Retry
            </button>
        </div>
    `;
}

function renderLaunchHistoryMessage(tone, message) {
    const container = document.getElementById('launch-history-inline-message');
    if (!container) return;

    const classes = tone === 'warning'
        ? 'border-amber-100 bg-amber-50 text-amber-800'
        : 'border-blue-100 bg-blue-50 text-blue-800';
    container.className = `mb-4 p-3 rounded-lg border text-sm ${classes}`;
    container.textContent = message;
    container.classList.remove('hidden');
}

function clearLaunchHistoryMessage() {
    const container = document.getElementById('launch-history-inline-message');
    if (!container) return;
    container.textContent = '';
    container.className = 'hidden mb-4';
}

function setLaunchHistoryRefreshDisabled(disabled) {
    const button = document.getElementById('launch-history-refresh-btn');
    if (!button) return;
    button.disabled = disabled;
    button.classList.toggle('opacity-50', disabled);
    button.classList.toggle('cursor-not-allowed', disabled);
}

function setLaunchHistoryRegionBusy(id, busy) {
    const element = document.getElementById(id);
    if (!element) return;
    element.setAttribute('aria-busy', busy ? 'true' : 'false');
}

function focusLaunchHistoryElement(id) {
    if (!id || typeof window === 'undefined') return;
    window.setTimeout(() => {
        const element = document.getElementById(id);
        if (element && typeof element.focus === 'function') {
            element.focus({ preventScroll: true });
        }
    }, 0);
}

function launchHistoryViewButtonId(launchId) {
    return `launch-history-view-${String(launchId || 'unknown').replace(/[^a-zA-Z0-9_-]/g, '-')}`;
}

function statusText(status) {
    return status ? String(status) : 'unknown';
}

function statusBadge(status) {
    const normalized = statusText(status).toLowerCase();
    const classes = {
        succeeded: 'bg-green-100 text-green-700',
        partial_success: 'bg-amber-100 text-amber-800',
        failed: 'bg-red-100 text-red-700',
        running: 'bg-blue-100 text-blue-700',
        planned: 'bg-gray-100 text-gray-700',
        draft: 'bg-gray-100 text-gray-700',
        skipped: 'bg-amber-100 text-amber-800',
        canceled: 'bg-gray-200 text-gray-700',
        unknown: 'bg-gray-100 text-gray-600'
    };
    return `<span class="px-2 py-0.5 rounded-full text-xs font-medium ${classes[normalized] || classes.unknown}">${escapeHtml(formatLaunchStatusLabel(normalized))}</span>`;
}

function countChip(label, value, tone) {
    const classes = {
        gray: 'bg-gray-100 text-gray-700',
        green: 'bg-green-100 text-green-700',
        red: 'bg-red-100 text-red-700',
        amber: 'bg-amber-100 text-amber-800'
    };
    return `<span class="px-2 py-1 rounded-full text-xs font-medium ${classes[tone] || classes.gray}">${escapeHtml(label)} ${escapeHtml(value)}</span>`;
}

function normalizeLaunchCounts(counts) {
    const source = counts && typeof counts === 'object' ? counts : {};
    return {
        total: numericCount(source.total),
        succeeded: numericCount(source.succeeded),
        failed: numericCount(source.failed),
        skipped: numericCount(source.skipped)
    };
}

function numericCount(value) {
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? number : 0;
}

function identityLabel(identity, fallback) {
    if (!identity || typeof identity !== 'object') return fallback;
    return identity.name || identity.id || fallback;
}

function formatModeLabel(mode) {
    const value = mode ? String(mode) : 'unknown';
    return value
        .replace(/[_-]+/g, ' ')
        .replace(/\b\w/g, char => char.toUpperCase());
}

function formatLaunchStatusLabel(status) {
    const value = status ? String(status) : 'unknown';
    const words = value.replace(/[_-]+/g, ' ').toLowerCase();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Unknown';
}

function formatLaunchTime(value) {
    if (!value) return 'Not recorded';
    if (typeof getRelativeTime === 'function') {
        return getRelativeTime(value);
    }
    return formatLaunchDateTime(value);
}

function formatLaunchDateTime(value) {
    if (!value) return 'Not recorded';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return 'Not recorded';
    return date.toLocaleString('en-US', {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit'
    });
}

function truncateText(value, maxLength) {
    const text = String(value || '');
    if (text.length <= maxLength) return text;
    return `${text.slice(0, maxLength - 1)}...`;
}

function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[char]));
}

function escapeAttr(value) {
    return escapeHtml(value);
}

if (typeof window !== 'undefined') {
    window.showLaunchHistoryView = showLaunchHistoryView;
    window.showLaunchHistoryList = showLaunchHistoryList;
    window.setLaunchHistoryNavActive = setLaunchHistoryNavActive;
    window.refreshLaunchHistory = refreshLaunchHistory;
    window.loadLaunchHistoryDetail = loadLaunchHistoryDetail;
}

if (typeof module !== 'undefined') {
    module.exports = {
        normalizeLaunchCounts,
        identityLabel,
        formatModeLabel,
        formatLaunchStatusLabel,
        statusText,
        truncateText,
        getLaunchRecoverySummary,
        getLaunchItemRecoveryModel,
        formatLaunchRetrySignal,
        countItemsWithResultIds,
        getLaunchItemResultIds,
        escapeHtml
    };
}
