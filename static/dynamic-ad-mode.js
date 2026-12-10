// ============================================
// Dynamic Ad Mode Functions
// ============================================
// Handles dynamic creative ad mode where multiple assets,
// headlines, and primary texts are combined into a single ad.
//
// Dependencies:
// - uploadQueue (global from app.js)
// - showToast (from ui-components.js)

// Toggle Dynamic Ad mode
function toggleDynamicMode() {
    const isDynamic = document.getElementById('createDynamicAd').checked;
    const dynamicSection = document.getElementById('dynamicAdCopySection');
    const combinationCounter = document.getElementById('combinationCounter');

    // Show/hide the dynamic ad copy fields
    if (isDynamic) {
        dynamicSection.classList.remove('hidden');
        combinationCounter.classList.remove('hidden');
        updateCombinationCount();
    } else {
        dynamicSection.classList.add('hidden');
        combinationCounter.classList.add('hidden');
    }

    updateRemoveButtons();
    if (typeof renderLaunchReview === 'function') {
        renderLaunchReview();
    }
}

// Add a new headline field
function addHeadlineField() {
    const container = document.getElementById('headlinesContainer');
    const currentCount = container.querySelectorAll('.headline-field').length;

    if (currentCount >= 5) {
        showToast('Maximum 5 headlines allowed', 'warning');
        return;
    }

    const newField = document.createElement('div');
    newField.className = 'headline-field flex gap-2';
    newField.innerHTML = `
        <input type="text" class="headline-input flex-1 px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:border-blue-500" placeholder="Enter headline ${currentCount + 1}" oninput="updateCombinationCount()">
        <button type="button" class="remove-field-btn bg-red-500 text-white px-3 py-2 rounded-lg hover:bg-red-600 transition" onclick="removeField(this, 'headline')">×</button>
    `;
    container.appendChild(newField);

    updateHeadlineCount();
    updateRemoveButtons();
    updateCombinationCount();
}

// Add a new primary text field
function addPrimaryTextField() {
    const container = document.getElementById('primaryTextsContainer');
    const currentCount = container.querySelectorAll('.primary-text-field').length;

    if (currentCount >= 5) {
        showToast('Maximum 5 primary texts allowed', 'warning');
        return;
    }

    const newField = document.createElement('div');
    newField.className = 'primary-text-field flex gap-2';
    newField.innerHTML = `
        <textarea class="primary-text-input flex-1 px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:border-blue-500 min-h-[80px] resize-y" placeholder="Enter primary text ${currentCount + 1}" oninput="updateCombinationCount()"></textarea>
        <button type="button" class="remove-field-btn bg-red-500 text-white px-3 py-2 rounded-lg hover:bg-red-600 transition self-start" onclick="removeField(this, 'primaryText')">×</button>
    `;
    container.appendChild(newField);

    updatePrimaryTextCount();
    updateRemoveButtons();
    updateCombinationCount();
}

// Remove a field
function removeField(button, type) {
    const container = type === 'headline'
        ? document.getElementById('headlinesContainer')
        : document.getElementById('primaryTextsContainer');
    const fields = container.querySelectorAll(type === 'headline' ? '.headline-field' : '.primary-text-field');

    // Don't remove if it's the last one
    if (fields.length <= 1) {
        return;
    }

    button.parentElement.remove();

    if (type === 'headline') {
        updateHeadlineCount();
    } else {
        updatePrimaryTextCount();
    }
    updateRemoveButtons();
    updateCombinationCount();
}

// Update headline count display
function updateHeadlineCount() {
    const count = document.querySelectorAll('.headline-field').length;
    const countEl = document.getElementById('headlineCount');
    if (countEl) countEl.textContent = `(${count}/5)`;
}

// Update primary text count display
function updatePrimaryTextCount() {
    const count = document.querySelectorAll('.primary-text-field').length;
    const countEl = document.getElementById('primaryTextCount');
    if (countEl) countEl.textContent = `(${count}/5)`;
}

// Update remove button visibility
function updateRemoveButtons() {
    const isDynamic = document.getElementById('createDynamicAd')?.checked || false;
    const headlineFields = document.querySelectorAll('.headline-field');
    const primaryTextFields = document.querySelectorAll('.primary-text-field');

    // Show remove buttons only if more than 1 field
    headlineFields.forEach(field => {
        const btn = field.querySelector('.remove-field-btn');
        if (btn) {
            btn.classList.toggle('hidden', headlineFields.length <= 1);
        }
    });

    primaryTextFields.forEach(field => {
        const btn = field.querySelector('.remove-field-btn');
        if (btn) {
            btn.classList.toggle('hidden', primaryTextFields.length <= 1);
        }
    });
}

// Update combination count
// Note: Accesses global `uploadQueue` from app.js at runtime
function updateCombinationCount() {
    const numAssets = uploadQueue.filter(item => item.status === 'queued').length;
    // Count only filled fields, minimum 1 (template fallback)
    const filledHeadlines = getHeadlines().length || 1;
    const filledPrimaryTexts = getPrimaryTexts().length || 1;

    const combinations = (numAssets || 1) * filledHeadlines * filledPrimaryTexts;
    const countEl = document.getElementById('combinationCount');
    if (countEl) countEl.textContent = combinations;

    // Update asset count
    const assetCountEl = document.getElementById('assetCount');
    if (assetCountEl) {
        assetCountEl.innerHTML = `<svg class="w-4 h-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H4a2 2 0 00-2 2v12a2 2 0 002 2z"/></svg>${numAssets} assets`;
    }

    // Update field counts to show filled/max
    const headlineCountEl = document.getElementById('headlineCount');
    if (headlineCountEl) headlineCountEl.textContent = `(${getHeadlines().length === 0 ? 'template' : filledHeadlines}/5)`;

    const primaryTextCountEl = document.getElementById('primaryTextCount');
    if (primaryTextCountEl) primaryTextCountEl.textContent = `(${getPrimaryTexts().length === 0 ? 'template' : filledPrimaryTexts}/5)`;

    if (typeof renderLaunchReview === 'function') {
        renderLaunchReview();
    }
}

// Get all headlines as array
function getHeadlines() {
    const inputs = document.querySelectorAll('.headline-input');
    return Array.from(inputs).map(input => input.value.trim()).filter(v => v);
}

// Get all primary texts as array
function getPrimaryTexts() {
    const inputs = document.querySelectorAll('.primary-text-input');
    return Array.from(inputs).map(input => input.value.trim()).filter(v => v);
}

// Check if dynamic ad mode is enabled
function isDynamicAdMode() {
    return document.getElementById('createDynamicAd')?.checked || false;
}

// Suggest Dynamic Ad mode when 2+ files are queued, but never change the
// upload mode on the user's behalf. The checked state is the request contract
// read by upload-handler.js, so silently toggling it can change one upload into
// a materially different Meta operation.
let _dynamicAdSuggested = false;

function maybeSuggestDynamicAd() {
    if (_dynamicAdSuggested) return;
    if (typeof uploadQueue === 'undefined') return;
    const queuedCount = uploadQueue.filter(i => i.status === 'queued').length;
    if (queuedCount < 2) return;
    const checkbox = document.getElementById('createDynamicAd');
    if (!checkbox || checkbox.checked) return;
    _dynamicAdSuggested = true;
    if (typeof showToast === 'function') {
        showToast(
            'Multiple files detected. Turn on Create as Dynamic Ad if you want to combine them; otherwise they will upload as separate ads.',
            'info',
            6000
        );
    }
}
