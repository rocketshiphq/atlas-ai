// ============================================
// Upload Handler Module
// ============================================
// Handles file uploads to Meta Ads, including:
// - Drag and drop file handling
// - Individual ad uploads
// - Dynamic ad batch uploads
// - Queue/results clearing
//
// Dependencies:
// - Atlas.state (uploadQueue, activeQueueTab, queueSelectedIndices)
// - templateSelect, adsetSelect (from app.js)
// - renderQueue() from queue.js
// - isDynamicAdMode(), getHeadlines(), getPrimaryTexts() from dynamic-ad-mode.js
// - saveUploadSession() from upload-history.js
// - showToast() from ui-components.js

// ============================================
// DOM Elements (re-queried for module isolation)
// ============================================
const dropZone = document.getElementById('drop-zone');
const fileInput = document.getElementById('file-input');
const clearQueueBtn = document.getElementById('clear-queue-btn');
const clearResultsBtn = document.getElementById('clear-results-btn');

// ============================================
// Response Parsing
// ============================================

// Infrastructure errors (proxy 413/502, edge HTML pages) are not JSON; parsing
// them blind produces "Unexpected token '<'" instead of an actionable message.
async function parseUploadResponse(response) {
    const raw = await response.text();
    try {
        return JSON.parse(raw);
    } catch (e) {
        if (response.status === 413) {
            throw new Error('Upload rejected: file too large for a single request (HTTP 413). Please report this — the server upload limit may need raising.');
        }
        throw new Error(`Server returned an unexpected response (HTTP ${response.status}). Please retry; report if it persists.`);
    }
}

// ============================================
// Drag and Drop Handlers
// ============================================

// Prevent browser from opening files dropped anywhere on the page
['dragenter', 'dragover', 'drop'].forEach(evt => {
    document.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
    });
});

if (dropZone && fileInput) {
    dropZone.addEventListener('click', () => fileInput.click());

    dropZone.addEventListener('dragenter', (e) => {
        e.preventDefault();
        e.stopPropagation();
    });

    dropZone.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = 'copy';
        dropZone.classList.add('drag-over');
    });

    dropZone.addEventListener('dragleave', (e) => {
        e.stopPropagation();
        dropZone.classList.remove('drag-over');
    });

    dropZone.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropZone.classList.remove('drag-over');
        console.log('[Drop] Files received:', e.dataTransfer.files.length);
        handleFiles(e.dataTransfer.files);
    });

    fileInput.addEventListener('change', (e) => {
        handleFiles(e.target.files);
        fileInput.value = '';
    });

    console.log('[Upload Handler] Drop zone handlers attached successfully');
} else {
    console.error('[Upload Handler] Drop zone NOT found!', { dropZone: !!dropZone, fileInput: !!fileInput });
}

// ============================================
// File Handling
// ============================================
function handleFiles(files) {
    let addedCount = 0;

    for (const file of files) {
        const isImage = file.type.startsWith('image/');
        const isVideo = file.type.startsWith('video/');

        if (!isImage && !isVideo) continue;

        // Create thumbnail URL for preview
        const thumbnailUrl = URL.createObjectURL(file);

        uploadQueue.push({
            file: file,
            name: file.name,
            parentFolder: 'Local',
            fullPath: file.name,
            type: isImage ? 'image' : 'video',
            status: 'queued',
            adId: null,
            thumbnailUrl: thumbnailUrl,
            source: 'local'
        });
        addedCount++;
    }

    // Auto-switch to Queue tab when new files are added
    if (addedCount > 0) {
        activeQueueTab = 'queue';
    }

    renderQueue();

    // Show feedback for newly added files
    if (addedCount > 0) {
        showToast(`${addedCount} file${addedCount > 1 ? 's' : ''} added to queue`, 'success', 3000);
        pulseQueueBadge();
    }
}

function pulseQueueBadge() {
    const badge = document.getElementById('queue-count-badge');
    if (badge) {
        badge.classList.remove('badge-pulse');
        // Force reflow to restart animation
        void badge.offsetWidth;
        badge.classList.add('badge-pulse');
    }
}

// ============================================
// Upload Button Handler
// ============================================
document.getElementById('upload-all-btn')?.addEventListener('click', () => {
    handleUploadAllClick();
});

async function handleUploadAllClick(options = {}) {
    const template = templateSelect.getValue();
    const adSet = adsetSelect.getValue();

    if (!template || !adSet) {
        showToast('Please select a Template Ad and Target Ad Set', 'warning');
        return;
    }

    // Check if page is selected (required for upload)
    if (!selectedPage?.id) {
        showToast('Please select a Facebook Page before uploading', 'warning');
        return;
    }

    // Determine which items to upload: selected queued items, or all queued if none selected
    const indicesToUpload = getUploadAllIndicesToUpload();

    if (indicesToUpload.length === 0) {
        showToast('No queued assets to upload', 'warning');
        return;
    }

    if (!options.skipLaunchConfirmation) {
        const preflight = buildLaunchUploadPreflight(getCurrentLaunchUploadReviewModel());

        if (!preflight.canUpload) {
            showToast(buildLaunchUploadBlockedMessage(preflight), 'warning', 9000);
            return;
        }

        showLaunchUploadConfirmation(preflight, () => {
            void handleUploadAllClick({ skipLaunchConfirmation: true });
        });
        return;
    }

    const uploadBtn = document.getElementById('upload-all-btn');
    uploadBtn.disabled = true;
    uploadBtn.textContent = 'Uploading...';

    // Check if Dynamic Ad mode is enabled
    if (isDynamicAdMode()) {
        // DYNAMIC AD MODE: Upload all files together as one batch
        await uploadDynamicAd(indicesToUpload, template, adSet, uploadBtn);
    } else {
        // STANDARD MODE: Upload files one by one
        await uploadIndividualAds(indicesToUpload, template, adSet, uploadBtn);
    }

    // Clear selection after upload
    queueSelectedIndices.clear();

    // Save upload session to history
    saveUploadSession();

    // Check if any items are still queued
    const hasQueuedItems = uploadQueue.some(item => item.status === 'queued');
    if (hasQueuedItems) {
        uploadBtn.disabled = false;
        uploadBtn.textContent = 'Upload All';
    } else {
        uploadBtn.disabled = true;
        uploadBtn.textContent = 'All Uploaded';

        // Auto-switch to Results tab when all uploads complete
        activeQueueTab = 'results';
    }

    renderQueue();
}

function getUploadAllIndicesToUpload() {
    const selectedQueuedIndices = Array.from(queueSelectedIndices || [])
        .filter(index => uploadQueue[index]?.status === 'queued');

    if (selectedQueuedIndices.length > 0) {
        return selectedQueuedIndices;
    }

    return uploadQueue
        .map((item, index) => item.status === 'queued' ? index : -1)
        .filter(index => index >= 0);
}

function getCurrentLaunchUploadReviewModel() {
    if (typeof getLaunchReviewModel !== 'function') return null;

    try {
        return getLaunchReviewModel();
    } catch (error) {
        console.error('Launch Review preflight failed:', error);
        return null;
    }
}

function buildLaunchUploadPreflight(model, options = {}) {
    if (!model) {
        return {
            available: false,
            canUpload: true,
            targetAssetCount: 0,
            estimatedAds: 0,
            isDynamic: false,
            validationRows: [],
            blockers: [],
            advisories: [],
            namingAdvisoryCount: 0,
            csvAppliedNameCount: 0,
            validationSummary: 'Unavailable'
        };
    }

    const resolvedValidationRows = Array.isArray(model.validationRows)
        ? model.validationRows
        : getLaunchUploadValidationRows(model, options);
    const validationRows = Array.isArray(resolvedValidationRows) ? resolvedValidationRows : [];
    const blockers = validationRows.filter(row => row.status === 'blocker');
    const advisories = validationRows.filter(row => row.status === 'advisory');
    const namingChecks = getLaunchUploadNamingChecks(model, options);
    const namingAdvisoryCount = namingChecks.filter(check => check.kind !== 'tokens').length;
    const csvAppliedNameCount = getLaunchUploadAppliedCsvNameCount(options);

    return {
        available: true,
        canUpload: blockers.length === 0,
        targetAssetCount: Number(model.targetAssetCount || 0),
        estimatedAds: Number(model.estimatedAds || 0),
        isDynamic: Boolean(model.isDynamic),
        validationRows,
        blockers,
        advisories,
        namingAdvisoryCount,
        csvAppliedNameCount,
        validationSummary: summarizeLaunchUploadValidation(validationRows, options)
    };
}

function getLaunchUploadValidationRows(model, options) {
    if (typeof options.getValidationRows === 'function') {
        return options.getValidationRows(model);
    }
    if (typeof getLaunchValidationRows === 'function') {
        return getLaunchValidationRows(model);
    }
    return [];
}

function getLaunchUploadNamingChecks(model, options) {
    if (typeof options.getNamingChecks === 'function') {
        return options.getNamingChecks(model.planRows || []);
    }
    if (typeof getLaunchNamingChecks === 'function') {
        return getLaunchNamingChecks(model.planRows || []);
    }
    return [];
}

function summarizeLaunchUploadValidation(rows, options = {}) {
    const safeRows = Array.isArray(rows) ? rows : [];

    if (typeof options.validationSummary === 'function') {
        return options.validationSummary(safeRows);
    }
    if (typeof launchValidationSummary === 'function') {
        return launchValidationSummary(safeRows);
    }

    const blockers = safeRows.filter(row => row.status === 'blocker').length;
    const advisories = safeRows.filter(row => row.status === 'advisory').length;
    if (blockers > 0) return `${blockers} blocker${blockers === 1 ? '' : 's'}`;
    if (advisories > 0) return `${advisories} advisor${advisories === 1 ? 'y' : 'ies'}`;
    return 'Ready';
}

function getLaunchUploadAppliedCsvNameCount(options = {}) {
    if (typeof options.getAppliedCsvNameCount === 'function') {
        return options.getAppliedCsvNameCount();
    }
    if (typeof getLaunchMatrixAppliedQueueCount === 'function') {
        return getLaunchMatrixAppliedQueueCount();
    }
    return 0;
}

function buildLaunchUploadBlockedMessage(preflight) {
    const details = preflight.blockers
        .map(row => `${row.label}: ${row.detail}`)
        .filter(Boolean)
        .join('; ');
    return details
        ? `Launch Review blocked this upload. ${details}.`
        : 'Launch Review blocked this upload. Fix the highlighted setup or asset issue before uploading.';
}

function showLaunchUploadConfirmation(preflight, onConfirm) {
    const title = preflight.advisories.length || preflight.namingAdvisoryCount
        ? 'Review warnings before upload'
        : 'Confirm Meta upload';
    const message = buildLaunchUploadConfirmationMessage(preflight);

    if (typeof showWarningModal === 'function') {
        showWarningModal(title, message, 'Upload to Meta', onConfirm);
        return;
    }

    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
        if (window.confirm(`${title}\n\n${message}`)) onConfirm();
        return;
    }

    onConfirm();
}

function buildLaunchUploadConfirmationMessage(preflight) {
    if (!preflight.available) {
        return 'Launch Review summary is unavailable. Upload All will use the currently queued assets and selected setup.';
    }

    const lines = [
        `Upload ${preflight.targetAssetCount} ${pluralizeLaunchUpload(preflight.targetAssetCount, 'asset', 'assets')} and create ${preflight.estimatedAds} ${pluralizeLaunchUpload(preflight.estimatedAds, 'ad row', 'ad rows')}.`,
        `Mode: ${preflight.isDynamic ? 'Dynamic Ad' : 'Individual ads'}.`,
        `Validation: ${preflight.validationSummary}.`,
        `Naming: ${preflight.namingAdvisoryCount ? `${preflight.namingAdvisoryCount} ${pluralizeLaunchUpload(preflight.namingAdvisoryCount, 'advisory', 'advisories')}` : 'clear'}.`,
        preflight.csvAppliedNameCount
            ? `CSV names: ${preflight.csvAppliedNameCount} applied; CSV rows will not upload.`
            : 'CSV preview: read-only; CSV rows will not upload.'
    ];

    const advisoryDetails = preflight.advisories
        .slice(0, 3)
        .map(row => `${row.label}: ${row.detail}`);

    if (advisoryDetails.length) {
        const hiddenCount = preflight.advisories.length - advisoryDetails.length;
        lines.push(`Warnings: ${advisoryDetails.join('; ')}${hiddenCount > 0 ? `; +${hiddenCount} more` : ''}.`);
    }

    return lines.join('\n');
}

function pluralizeLaunchUpload(count, singular, plural) {
    return count === 1 ? singular : plural;
}

function getUploadItemAdName(item) {
    const appliedName = String(item?.launchMatrixAdName || '').trim();
    if (appliedName) return appliedName;
    return String(item?.name || 'Untitled asset').replace(/\.[^/.]+$/, '');
}

// ============================================
// Standard Upload (One Ad Per File)
// ============================================
async function uploadIndividualAds(indicesToUpload, template, adSet, uploadBtn) {
    const totalCount = indicesToUpload.length;
    let uploadedCount = 0;

    for (const i of indicesToUpload) {
        const item = uploadQueue[i];
        if (!item || item.status !== 'queued') continue;

        uploadedCount++;
        item.status = 'uploading';
        renderQueue();

        try {
            let fileToUpload = item.file;

            // If this is a Google Drive file without a local file, download it just-in-time
            if (!fileToUpload && item.googleFileId) {
                uploadBtn.textContent = `Downloading ${uploadedCount}/${totalCount}...`;

                const downloadResponse = await fetch(`/api/google/file/${item.googleFileId}/content`);
                if (!downloadResponse.ok) {
                    throw new Error(`Failed to download file from Google Drive`);
                }

                const blob = await downloadResponse.blob();
                fileToUpload = new File([blob], item.name, { type: item.mimeType || blob.type });
            }

            uploadBtn.textContent = `Uploading ${uploadedCount}/${totalCount}...`;

            if (!fileToUpload) {
                throw new Error('No file to upload');
            }

            const formData = new FormData();
            formData.append('file', fileToUpload);
            formData.append('template_ad_id', template);
            formData.append('ad_set_id', adSet);
            formData.append('ad_name', getUploadItemAdName(item));
            // Tells the backend the user has confirmed publishing under a page
            // different from the template's actor_id (via the 'Change Anyway' modal).
            formData.append('acknowledge_page_change', window.acknowledgedPageChange ? 'true' : 'false');

            const response = await mutationFetch('/api/upload/file', {
                body: formData,
            });

            const data = await parseUploadResponse(response);

            if (data.success && data.ad_id) {
                item.status = 'success';
                item.adId = data.ad_id;
            } else if (data.success) {
                // Asset uploaded but no ad was created (e.g. a soft warning). Don't
                // report it as a clean success — surface it as skipped with the reason.
                item.status = 'skipped';
                item.adId = data.asset_id;
                item.error = data.warning || 'Asset uploaded but no ad was created.';
            } else {
                item.status = 'failed';
                // Surface FastAPI HTTPException 'detail' (used by pre-flight halts) before generic fallback
                item.error = data.error || data.detail || 'Upload failed';
            }

            // Release file reference to free memory (important for large files)
            fileToUpload = null;
        } catch (error) {
            console.error(`Error uploading ${item.name}:`, error);
            item.status = 'failed';
            item.error = error.message;
        }

        renderQueue();
        await new Promise(resolve => setTimeout(resolve, 500));
    }
}

// ============================================
// Dynamic Ad Upload (Multiple Files as One Ad)
// ============================================
async function uploadDynamicAd(indicesToUpload, template, adSet, uploadBtn) {
    // Mark all items as uploading
    for (const i of indicesToUpload) {
        if (uploadQueue[i]) uploadQueue[i].status = 'uploading';
    }
    renderQueue();

    try {
        // Collect all files
        const formData = new FormData();
        let filesCount = 0;

        for (const i of indicesToUpload) {
            const item = uploadQueue[i];
            if (!item) continue;

            let fileToUpload = item.file;

            // Download Google Drive files if needed
            if (!fileToUpload && item.googleFileId) {
                uploadBtn.textContent = `Downloading ${item.name}...`;
                const downloadResponse = await fetch(`/api/google/file/${item.googleFileId}/content`);
                if (!downloadResponse.ok) {
                    throw new Error(`Failed to download ${item.name} from Google Drive`);
                }
                const blob = await downloadResponse.blob();
                fileToUpload = new File([blob], item.name, { type: item.mimeType || blob.type });
            }

            if (fileToUpload) {
                formData.append('files', fileToUpload);
                filesCount++;
            }
        }

        if (filesCount === 0) {
            throw new Error('No files to upload');
        }

        uploadBtn.textContent = `Creating Dynamic Ad (${filesCount} assets)...`;

        // Add other form data
        formData.append('ad_set_id', adSet);
        formData.append('template_ad_id', template);
        formData.append('ad_name', `Dynamic Ad - ${filesCount} assets`);
        formData.append('create_dynamic_ad', 'true');

        // Get headlines and primary texts (may be empty - will fall back to template)
        const headlines = getHeadlines();
        const primaryTexts = getPrimaryTexts();
        const webLink = document.getElementById('dynamicWebLink')?.value || '';

        formData.append('headlines', JSON.stringify(headlines));
        formData.append('primary_texts', JSON.stringify(primaryTexts));
        formData.append('web_link', webLink);
        // Mirror of the single-file upload flag for the template-page mismatch check
        formData.append('acknowledge_page_change', window.acknowledgedPageChange ? 'true' : 'false');

        const response = await mutationFetch('/api/upload/batch', {
            body: formData,
        });

        const data = await parseUploadResponse(response);

        if (data.ad_id || data.status === 'completed') {
            // Success - mark items appropriately
            const skippedAssets = data.skipped_assets || [];
            const assetsUsed = data.assets_used || filesCount;

            for (const i of indicesToUpload) {
                if (uploadQueue[i]) {
                    // Check if this file was skipped
                    if (skippedAssets.includes(uploadQueue[i].name)) {
                        uploadQueue[i].status = 'skipped';
                        uploadQueue[i].error = 'Exceeded 10 asset limit';
                    } else {
                        uploadQueue[i].status = 'success';
                        uploadQueue[i].adId = data.ad_id;
                    }
                }
            }

            const combos = data.combinations || (assetsUsed * Math.max(1, headlines.length) * Math.max(1, primaryTexts.length));
            let message = `Dynamic Ad created successfully!\nAd ID: ${data.ad_id}\nAssets used: ${assetsUsed}\nFacebook will test ~${combos} combinations.`;

            if (skippedAssets.length > 0) {
                message += `\n\nNote: ${skippedAssets.length} file(s) were skipped (Meta limit is 10):\n- ${skippedAssets.join('\n- ')}`;
            }

            showToast(message, 'success', 8000);

            // Surface per-file upload failures even when the ad was created, so a
            // partial success is never silently reported as a clean success. Mark
            // any queued item whose filename appears in an error as failed.
            const uploadErrors = Array.isArray(data.errors) ? data.errors : [];
            // Match the filename as a whole token, not a loose substring, so
            // 'ad.mp4' does not match an error about 'my_ad.mp4'. The backend
            // wraps the filename in single quotes ("Upload failed for 'X': ...")
            // or prefixes it ("X: <msg>"); match either delimited form.
            const errorMentionsFile = (err, name) =>
                typeof err === 'string' && (err.includes(`'${name}'`) || err.startsWith(`${name}:`));
            if (uploadErrors.length > 0) {
                for (const i of indicesToUpload) {
                    const item = uploadQueue[i];
                    if (item && item.status === 'success') {
                        const match = uploadErrors.find(e => errorMentionsFile(e, item.name));
                        if (match) {
                            item.status = 'failed';
                            item.error = match;
                        }
                    }
                }
                showToast(
                    `${uploadErrors.length} file(s) failed to upload:\n- ${uploadErrors.join('\n- ')}`,
                    'warning',
                    10000
                );
            }

            // Daily-volume advisory (never blocks; informational only)
            if (data.volume_warning) {
                const lvl = data.volume_warning.level === 'prominent' ? 'warning' : 'info';
                showToast(data.volume_warning.message, lvl, 10000);
            }
        } else {
            // Failed
            const errorMsg = data.error || data.detail || 'Failed to create dynamic ad';
            for (const i of indicesToUpload) {
                if (uploadQueue[i]) {
                    uploadQueue[i].status = 'failed';
                    uploadQueue[i].error = errorMsg;
                }
            }
            showToast(`Failed to create Dynamic Ad: ${errorMsg}`, 'error');
        }
    } catch (error) {
        console.error('Error creating dynamic ad:', error);
        for (const i of indicesToUpload) {
            if (uploadQueue[i]) {
                uploadQueue[i].status = 'failed';
                uploadQueue[i].error = error.message;
            }
        }
        showToast(`Error: ${error.message}`, 'error');
    }

    renderQueue();
}

// ============================================
// Clear Queue/Results Handlers
// ============================================
clearQueueBtn?.addEventListener('click', () => {
    // Only remove items that are still queued (not uploading/completed)
    uploadQueue = uploadQueue.filter(item => item.status !== 'queued');
    queueSelectedIndices.clear();
    renderQueue();
});

clearResultsBtn?.addEventListener('click', () => {
    // Only remove completed items (success, failed, skipped)
    uploadQueue = uploadQueue.filter(item => item.status === 'queued' || item.status === 'uploading');
    renderQueue();
});

if (typeof module !== 'undefined') {
    module.exports = {
        buildLaunchUploadPreflight,
        buildLaunchUploadBlockedMessage,
        buildLaunchUploadConfirmationMessage,
        getUploadItemAdName,
        getLaunchUploadAppliedCsvNameCount,
        summarizeLaunchUploadValidation,
        pluralizeLaunchUpload
    };
}
