// ============================================
// Upload History Management
// ============================================
// Tracks and displays recent upload sessions in the sidebar.
//
// Dependencies:
// - uploadHistory (global from app.js)
// - uploadQueue (global from app.js)
// - accountSelect, adsetSelect (globals from app.js)
// - getRelativeTime (function from app.js)

function uploadHistoryEscapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]));
}

function loadUploadHistory() {
    try {
        uploadHistory = JSON.parse(localStorage.getItem('atlas_upload_history') || '[]');
    } catch (e) {
        uploadHistory = [];
    }
    renderUploadHistory();
}

function saveUploadSession() {
    const results = uploadQueue.filter(item => item.status === 'success' || item.status === 'failed');
    if (results.length === 0) return;

    const accountData = accountSelect?.getData ? accountSelect.getData() : null;
    const adsetData = adsetSelect?.getData ? adsetSelect.getData() : null;

    const imageCount = results.filter(i => i.type === 'image').length;
    const videoCount = results.filter(i => i.type === 'video').length;
    const successCount = results.filter(i => i.status === 'success').length;
    const failedCount = results.filter(i => i.status === 'failed').length;

    const session = {
        id: Date.now().toString(),
        accountName: accountData?.name || accountSelect?.input?.value || 'Unknown Account',
        adSetName: adsetData?.name || adsetSelect?.input?.value || 'Unknown Ad Set',
        imageCount,
        videoCount,
        successCount,
        failedCount,
        timestamp: new Date().toISOString()
    };

    loadUploadHistory(); // Refresh from storage (without re-render)
    uploadHistory.unshift(session);
    uploadHistory = uploadHistory.slice(0, 30); // Keep last 30
    localStorage.setItem('atlas_upload_history', JSON.stringify(uploadHistory));
    renderUploadHistory();
}

function renderUploadHistory() {
    const container = document.getElementById('upload-history-list');
    const section = document.getElementById('upload-history-section');
    if (!container || !section) return;

    if (uploadHistory.length === 0) {
        section.classList.add('hidden');
        return;
    }

    section.classList.remove('hidden');
    const recent = uploadHistory.slice(0, 5);

    container.innerHTML = recent.map(session => {
        const timeAgo = getRelativeTime(session.timestamp);
        const hasFailures = session.failedCount > 0;

        return `
            <div class="py-2 border-b border-gray-100 last:border-0">
                <div class="flex items-center justify-between">
                    <span class="text-sm font-medium text-gray-700 truncate">${uploadHistoryEscapeHtml(session.accountName)}</span>
                    <span class="text-xs text-gray-400">${uploadHistoryEscapeHtml(timeAgo)}</span>
                </div>
                <div class="text-xs text-gray-500 truncate">${uploadHistoryEscapeHtml(session.adSetName)}</div>
                <div class="flex items-center gap-2 mt-1 text-xs">
                    ${session.videoCount > 0 ? `<span class="text-blue-600">🎬 ${uploadHistoryEscapeHtml(session.videoCount)}</span>` : ''}
                    ${session.imageCount > 0 ? `<span class="text-purple-600">🖼️ ${uploadHistoryEscapeHtml(session.imageCount)}</span>` : ''}
                    <span class="${hasFailures ? 'text-red-500' : 'text-green-600'}">
                        ${hasFailures ? `✗ ${uploadHistoryEscapeHtml(session.failedCount)} failed` : `✓ ${uploadHistoryEscapeHtml(session.successCount)}`}
                    </span>
                </div>
            </div>
        `;
    }).join('');
}
