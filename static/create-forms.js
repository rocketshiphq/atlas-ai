// ============================================
// Create Forms Module
// ============================================
// Handles creation of new ad sets and campaigns:
// - Create Ad Set form (from template)
// - Create Campaign + Ad Set form (from template)
//
// Dependencies:
// - SearchableSelect (from ui-components.js)
// - adsetSelect (from app.js)
// - adsets, campaigns, selectedAdset, adsetTemplateData (from state.js)
// - loadCampaigns() (from data-loaders.js)
// - showToast(), showSuccessModal() (from ui-components.js)

// ============================================
// Lazy-initialized Select Instances
// ============================================
let templateAdsetSelect = null;
let createAdsetCampaignSelect = null;
let templateCampaignSelect = null;
let campaignAdsetTemplateSelect = null;

// ============================================
// Initialize Create Ad Set Selects (lazy)
// ============================================
function initCreateAdsetSelect() {
    if (templateAdsetSelect) return;

    templateAdsetSelect = new SearchableSelect(document.getElementById('template-adset-select'), {
        onChange: async (value, data) => {
            adsetTemplateData = data;
            // Auto-fill name
            const nameInput = document.getElementById('new-adset-name');
            if (nameInput && data?.name) {
                nameInput.value = `${data.name} - Copy`;
            }
            // Auto-select the template's campaign in the campaign dropdown
            if (createAdsetCampaignSelect && data?.campaign?.id) {
                createAdsetCampaignSelect.setValue(data.campaign.id);
            }
        }
    });

    createAdsetCampaignSelect = new SearchableSelect(document.getElementById('create-adset-campaign-select'), {
        onChange: (value, data) => {
            // Campaign selected - nothing special needed here
        }
    });
}

// ============================================
// Initialize Create Campaign Selects (lazy)
// ============================================
function initCreateCampaignSelects() {
    if (templateCampaignSelect) return;

    templateCampaignSelect = new SearchableSelect(document.getElementById('template-campaign-select'), {
        onChange: (value, data) => {
            const nameInput = document.getElementById('new-campaign-name');
            if (nameInput && data?.name) {
                nameInput.value = `${data.name} - Copy`;
            }
        }
    });

    campaignAdsetTemplateSelect = new SearchableSelect(document.getElementById('campaign-adset-template-select'), {
        onChange: (value, data) => {
            const nameInput = document.getElementById('new-campaign-adset-name');
            if (nameInput && data?.name) {
                nameInput.value = `${data.name} - Copy`;
            }
        }
    });
}

// ============================================
// Show Create Ad Set Form
// ============================================
document.getElementById('show-create-adset-btn')?.addEventListener('click', async () => {
    document.getElementById('existing-adset-section').classList.add('hidden');
    document.getElementById('create-adset-section').classList.remove('hidden');
    document.getElementById('create-campaign-section').classList.add('hidden');

    // Dim the upload section while creating
    document.getElementById('upload-section')?.classList.add('upload-section-dimmed');

    initCreateAdsetSelect();

    // Populate template ad set dropdown
    const adsetOptions = adsetSelect.options || [];
    templateAdsetSelect.setOptions(adsetOptions);

    // Load and populate campaigns dropdown
    if (campaigns.length === 0) {
        createAdsetCampaignSelect.setLoading(true);
        await loadCampaigns();
        createAdsetCampaignSelect.setLoading(false);
    }
    const campaignOptions = campaigns.map(c => ({
        value: c.id,
        label: c.name,
        status: c.status,
        subtitle: c.objective ? c.objective.replace(/_/g, ' ').toLowerCase() : c.id,
        data: c
    }));
    createAdsetCampaignSelect.setOptions(campaignOptions);
});

// ============================================
// Cancel Create Ad Set
// ============================================
document.getElementById('cancel-create-adset-btn')?.addEventListener('click', () => {
    document.getElementById('existing-adset-section').classList.remove('hidden');
    document.getElementById('create-adset-section').classList.add('hidden');
    document.getElementById('new-adset-name').value = '';
    adsetTemplateData = null;
    if (templateAdsetSelect) templateAdsetSelect.clear();
    if (createAdsetCampaignSelect) createAdsetCampaignSelect.clear();

    // Remove dim from upload section
    document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');
});

// ============================================
// Show Create Campaign Form
// ============================================
document.getElementById('show-create-campaign-btn')?.addEventListener('click', async () => {
    document.getElementById('existing-adset-section').classList.add('hidden');
    document.getElementById('create-adset-section').classList.add('hidden');
    document.getElementById('create-campaign-section').classList.remove('hidden');

    // Dim the upload section while creating
    document.getElementById('upload-section')?.classList.add('upload-section-dimmed');

    initCreateCampaignSelects();

    const optimizationSelect = document.getElementById('new-campaign-optimization');
    const budgetRow = document.getElementById('new-campaign-budget-row');
    const overrideApp = document.getElementById('new-campaign-override-app');
    const updateAppFields = () => {
        const enabled = overrideApp?.checked || false;
        document.getElementById('new-campaign-app-fields')?.classList.toggle('hidden', !enabled);
        if (enabled) optimizationSelect.value = 'COPY';
        optimizationSelect.disabled = enabled;
        budgetRow?.classList.toggle('hidden', !enabled && optimizationSelect.value !== 'APP_INSTALLS');
    };
    if (optimizationSelect) optimizationSelect.onchange = updateAppFields;
    if (overrideApp) overrideApp.onchange = updateAppFields;
    updateAppFields();

    // The budget is spent in the AD ACCOUNT's currency, not USD. Labelling it
    // "USD" on a JPY or EUR account misstates what the user is about to spend.
    const budgetLabel = document.getElementById('new-campaign-budget-label');
    if (budgetLabel) {
        const currency = (typeof selectedAccountCurrency !== 'undefined' && selectedAccountCurrency)
            ? selectedAccountCurrency
            : 'account currency';
        budgetLabel.textContent = `Daily budget (${currency})`;
    }

    // Load campaigns if needed
    if (campaigns.length === 0) {
        templateCampaignSelect.setLoading(true);
        await loadCampaigns();
        templateCampaignSelect.setLoading(false);
    }

    const campaignOptions = campaigns.map(c => ({
        value: c.id,
        label: c.name,
        subtitle: `${c.objective} - ${c.status}`,
        data: c
    }));
    templateCampaignSelect.setOptions(campaignOptions);

    // Populate ad set template dropdown
    const adsetOptions = adsetSelect.options || [];
    campaignAdsetTemplateSelect.setOptions(adsetOptions);
});

// ============================================
// Cancel Create Campaign
// ============================================
document.getElementById('cancel-create-campaign-btn')?.addEventListener('click', () => {
    document.getElementById('existing-adset-section').classList.remove('hidden');
    document.getElementById('create-campaign-section').classList.add('hidden');
    document.getElementById('new-campaign-name').value = '';
    document.getElementById('new-campaign-adset-name').value = '';

    // Remove dim from upload section
    document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');
});

// ============================================
// Create Ad Set Button Handler
// ============================================
document.getElementById('create-adset-btn')?.addEventListener('click', async () => {
    const templateAdsetId = templateAdsetSelect?.getValue();
    const campaignId = createAdsetCampaignSelect?.getValue();
    const campaignData = createAdsetCampaignSelect?.getData();
    const adsetName = document.getElementById('new-adset-name')?.value?.trim();
    const isDynamicCreative = document.getElementById('new-adset-dynamic-creative')?.checked || false;

    if (!templateAdsetId) {
        showToast('Please select a template ad set to copy settings from', 'warning');
        return;
    }
    if (!campaignId) {
        showToast('Please select a campaign to create the ad set in', 'warning');
        return;
    }
    if (!adsetName) {
        showToast('Please enter a name for the new ad set', 'warning');
        return;
    }

    const createBtn = document.getElementById('create-adset-btn');
    createBtn.disabled = true;
    createBtn.textContent = 'Creating...';

    try {
        const campaignName = campaignData?.name || 'Unknown Campaign';

        // Create the new ad set in the selected campaign
        const { response, data: result } = await apiMutation('/api/meta/adset/create', {
            body: {
                template_adset_id: templateAdsetId,
                campaign_id: campaignId,
                name: adsetName,
                is_dynamic_creative: isDynamicCreative
            }
        });

        if (!response.ok) {
            throw new Error(result.detail || 'Failed to create ad set');
        }

        // Add to global adsets array
        const newAdset = {
            id: result.adset_id,
            name: adsetName,
            status: 'PAUSED',
            campaign: { id: campaignId, name: campaignName }
        };
        adsets.unshift(newAdset);

        // Success! Add to dropdown and select it
        const currentOptions = adsetSelect.options || [];
        adsetSelect.setOptions([{
            value: result.adset_id,
            label: adsetName,
            status: 'PAUSED',
            subtitle: `${campaignName} • NEW`,
            data: newAdset
        }, ...currentOptions]);
        adsetSelect.setValue(result.adset_id);
        selectedAdset = result.adset_id;

        // Reset form
        document.getElementById('existing-adset-section').classList.remove('hidden');
        document.getElementById('create-adset-section').classList.add('hidden');
        document.getElementById('new-adset-name').value = '';

        // Remove dim from upload section
        document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');

        showSuccessModal('Ad Set Created!', `"${adsetName}" has been created and is now active. You can start uploading ads to this ad set.`);

    } catch (error) {
        showToast(`Error: ${error.message}`, 'error');
    } finally {
        createBtn.disabled = false;
        createBtn.textContent = 'Create Ad Set';
        document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');
    }
});

// ============================================
// Create Campaign + Ad Set Button Handler
// ============================================
document.getElementById('create-campaign-btn')?.addEventListener('click', async () => {
    const templateCampaignId = templateCampaignSelect?.getValue();
    const campaignName = document.getElementById('new-campaign-name')?.value?.trim();
    const templateAdsetId = campaignAdsetTemplateSelect?.getValue();
    const adsetName = document.getElementById('new-campaign-adset-name')?.value?.trim();
    const isDynamicCreative = document.getElementById('new-campaign-dynamic-creative')?.checked || false;
    const optimization = document.getElementById('new-campaign-optimization')?.value || 'COPY';
    const dailyBudget = document.getElementById('new-campaign-daily-budget')?.value || '20';
    const overrideApp = document.getElementById('new-campaign-override-app')?.checked || false;
    const applicationId = document.getElementById('new-campaign-application-id')?.value?.trim();
    const objectStoreUrl = document.getElementById('new-campaign-store-url')?.value?.trim();
    if (overrideApp && (!/^\d+$/.test(applicationId || '') || !/^https:\/\/apps\.apple\.com\/.+\/id\d+\/?(?:[?#].*)?$/.test(objectStoreUrl || ''))) {
        showToast('Enter the target Meta app ID and its complete Apple App Store URL', 'warning');
        return;
    }
    if ((overrideApp || optimization === 'APP_INSTALLS') && (!Number.isFinite(Number(dailyBudget)) || Number(dailyBudget) <= 0)) {
        showToast('Enter a positive daily budget', 'warning');
        return;
    }
    const appIdentity = overrideApp ? {
        application_id: applicationId,
        object_store_url: objectStoreUrl,
        custom_event_type: 'PURCHASE'
    } : {};

    if (!templateCampaignId) {
        showToast('Please select a template campaign', 'warning');
        return;
    }
    if (!campaignName) {
        showToast('Please enter a campaign name', 'warning');
        return;
    }
    if (!templateAdsetId) {
        showToast('Please select a template ad set', 'warning');
        return;
    }
    if (!adsetName) {
        showToast('Please enter an ad set name', 'warning');
        return;
    }

    const createBtn = document.getElementById('create-campaign-btn');
    createBtn.disabled = true;
    createBtn.textContent = 'Creating campaign...';

    try {
        // 1. Create campaign
        const { response: campaignResponse, data: campaignResult } = await apiMutation('/api/meta/campaign/create', {
            body: {
                template_campaign_id: templateCampaignId,
                name: campaignName,
                optimization,
                ...appIdentity
            }
        });

        if (!campaignResponse.ok) {
            throw new Error(campaignResult.detail || 'Failed to create campaign');
        }

        createBtn.textContent = 'Creating ad set...';

        // 2. Create ad set in new campaign
        const { response: adsetResponse, data: adsetResult } = await apiMutation('/api/meta/adset/create', {
            body: {
                template_adset_id: templateAdsetId,
                campaign_id: campaignResult.campaign_id,
                name: adsetName,
                is_dynamic_creative: isDynamicCreative,
                optimization_goal: optimization === 'APP_INSTALLS' ? 'APP_INSTALLS' : undefined,
                daily_budget: overrideApp || optimization === 'APP_INSTALLS' ? dailyBudget : undefined,
                ...appIdentity,
                // The UI promises automatic bidding for app installs, so tell the
                // backend not to carry the template's bid cap across.
                automatic_bidding: overrideApp || optimization === 'APP_INSTALLS' ? true : undefined
            }
        });

        if (!adsetResponse.ok) {
            throw new Error(adsetResult.detail || 'Failed to create ad set');
        }

        // Add to global adsets array
        const newAdset = {
            id: adsetResult.adset_id,
            name: adsetName,
            status: 'PAUSED',
            campaign: { id: campaignResult.campaign_id, name: campaignName }
        };
        adsets.unshift(newAdset);

        // Success! Add to dropdown and select it
        const currentOptions = adsetSelect.options || [];
        adsetSelect.setOptions([{
            value: adsetResult.adset_id,
            label: adsetName,
            status: 'PAUSED',
            subtitle: `${campaignName} • NEW`,
            data: newAdset
        }, ...currentOptions]);
        adsetSelect.setValue(adsetResult.adset_id);
        selectedAdset = adsetResult.adset_id;

        // Reset form
        document.getElementById('existing-adset-section').classList.remove('hidden');
        document.getElementById('create-campaign-section').classList.add('hidden');
        document.getElementById('new-campaign-name').value = '';
        document.getElementById('new-campaign-adset-name').value = '';
        document.getElementById('new-campaign-override-app').checked = false;
        document.getElementById('new-campaign-application-id').value = '';
        document.getElementById('new-campaign-store-url').value = '';

        // Remove dim from upload section
        document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');

        const campaignState = overrideApp || optimization === 'APP_INSTALLS'
            ? 'The campaign is paused. Verify the ads and settings before activating it.'
            : 'They are now active.';
        showSuccessModal('Campaign & Ad Set Created!', `Campaign "${campaignName}" and ad set "${adsetName}" have been created. ${campaignState}`);

    } catch (error) {
        showToast(`Error: ${error.message}`, 'error');
    } finally {
        createBtn.disabled = false;
        createBtn.textContent = 'Create Campaign + Ad Set';
        document.getElementById('upload-section')?.classList.remove('upload-section-dimmed');
    }
});
