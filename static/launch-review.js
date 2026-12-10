// ============================================
// Launch Review
// ============================================
// Read-only Queue summary derived from the same state used by Upload All.

const PLACEMENT_SUFFIX_PATTERN = /(?:^|[_\-\s])(9x16|916|4x5|45|1x1|11|16x9|169|story|stories|reel|reels|feed|square|vertical|horizontal)(?=\.|[_\-\s]|$)/i;
const LAUNCH_REVIEW_PLACEMENT_PATTERNS = [
    { suffix: '_9x16_sz_story', aspect: '9:16' },
    { suffix: '_916_sz_story', aspect: '9:16' },
    { suffix: '_9x16_sz_reel', aspect: '9:16' },
    { suffix: '_916_sz_reel', aspect: '9:16' },
    { suffix: '_sz_stories', aspect: '9:16' },
    { suffix: '_horizontal', aspect: '16:9' },
    { suffix: '_vertical', aspect: '9:16' },
    { suffix: '_sz_story', aspect: '9:16' },
    { suffix: '_sz_reels', aspect: '9:16' },
    { suffix: '_stories', aspect: '9:16' },
    { suffix: '_instream', aspect: '16:9' },
    { suffix: '_sz_reel', aspect: '9:16' },
    { suffix: '_square', aspect: '1:1' },
    { suffix: '_16x9', aspect: '16:9' },
    { suffix: '_story', aspect: '9:16' },
    { suffix: '_reels', aspect: '9:16' },
    { suffix: '_feed', aspect: '1:1' },
    { suffix: '_9x16', aspect: '9:16' },
    { suffix: '_reel', aspect: '9:16' },
    { suffix: '_1x1', aspect: '1:1' },
    { suffix: '_916', aspect: '9:16' },
    { suffix: '_169', aspect: '16:9' },
    { suffix: '_4x5', aspect: '4:5' },
    { suffix: '_11', aspect: '1:1' },
    { suffix: '_45', aspect: '4:5' }
];

const LAUNCH_MATRIX_MAX_FILE_BYTES = 2 * 1024 * 1024;
const LAUNCH_MATRIX_PREVIEW_ROW_LIMIT = 5;
const LAUNCH_MATRIX_MOBILE_PREVIEW_ROW_LIMIT = 3;
const LAUNCH_MATRIX_CTA_VALUES = new Set([
    'APPLY_NOW',
    'BOOK_NOW',
    'BUY_NOW',
    'CALL_NOW',
    'CONTACT_US',
    'DONATE_NOW',
    'DOWNLOAD',
    'GET_DIRECTIONS',
    'GET_OFFER',
    'GET_QUOTE',
    'LEARN_MORE',
    'LISTEN_NOW',
    'MESSAGE_PAGE',
    'NO_BUTTON',
    'ORDER_NOW',
    'SEE_MORE',
    'SHOP_NOW',
    'SIGN_UP',
    'SUBSCRIBE',
    'WATCH_MORE',
    'WHATSAPP_MESSAGE'
]);
const LAUNCH_MATRIX_TEMPLATE_COLUMNS = [
    'ad_name',
    'creative_source',
    'primary_text',
    'headline',
    'destination_url',
    'cta',
    'ad_set',
    'campaign',
    'post_id',
    'placement_group'
];
const LAUNCH_NAMING_CHECK_VISIBLE_LIMIT = 4;
const LAUNCH_MATRIX_APPLY_WARNING_VISIBLE_LIMIT = 3;
const LAUNCH_MATRIX_COLUMN_DEFINITIONS = [
    {
        key: 'creative_source',
        label: 'Creative source',
        synonyms: ['creative_source', 'creative', 'creative_url', 'asset', 'asset_url', 'file', 'filename', 'media', 'media_url', 'image', 'video']
    },
    {
        key: 'destination_url',
        label: 'Destination URL',
        synonyms: ['destination_url', 'landing_page_url', 'website_url', 'url', 'link']
    },
    {
        key: 'ad_name',
        label: 'Ad name',
        synonyms: ['ad_name', 'name', 'ad']
    },
    {
        key: 'primary_text',
        label: 'Primary text',
        synonyms: ['primary_text', 'body', 'copy', 'text']
    },
    {
        key: 'headline',
        label: 'Headline',
        synonyms: ['headline', 'title']
    },
    {
        key: 'cta',
        label: 'CTA',
        synonyms: ['cta', 'call_to_action']
    },
    {
        key: 'ad_set',
        label: 'Ad set',
        synonyms: ['ad_set', 'adset', 'target_ad_set']
    },
    {
        key: 'campaign',
        label: 'Campaign',
        synonyms: ['campaign', 'campaign_name']
    },
    {
        key: 'post_id',
        label: 'Post ID',
        synonyms: ['post_id', 'existing_post_id', 'page_post_id']
    },
    {
        key: 'placement_group',
        label: 'Placement group',
        synonyms: ['placement_group', 'placement', 'placement_group_name']
    }
].map(definition => ({
    ...definition,
    normalizedSynonyms: definition.synonyms.map(normalizeLaunchMatrixHeader)
}));

let launchMatrixPreviewState = { status: 'idle' };

function getLaunchReviewTargetItems() {
    const queued = uploadQueue
        .map((item, index) => ({ item, index }))
        .filter(entry => entry.item && entry.item.status === 'queued');

    const selectedQueued = Array.from(queueSelectedIndices || [])
        .map(index => ({ item: uploadQueue[index], index }))
        .filter(entry => entry.item && entry.item.status === 'queued');

    return selectedQueued.length > 0 ? selectedQueued : queued;
}

function getLaunchReviewModel() {
    const targetEntries = getLaunchReviewTargetItems();
    const targetItems = targetEntries.map(entry => entry.item);
    const queuedCount = uploadQueue.filter(item => item.status === 'queued').length;
    const selectedQueuedCount = targetEntries.length < queuedCount ? targetEntries.length : 0;
    const isDynamic = typeof isDynamicAdMode === 'function' && isDynamicAdMode();
    const headlineCount = typeof getHeadlines === 'function' ? getHeadlines().length : 0;
    const primaryTextCount = typeof getPrimaryTexts === 'function' ? getPrimaryTexts().length : 0;
    const headlineFactor = Math.max(1, headlineCount);
    const primaryTextFactor = Math.max(1, primaryTextCount);
    const targetAssetCount = targetItems.length;
    const plan = getLaunchReviewPlan({
        targetEntries,
        isDynamic,
        headlineFactor,
        primaryTextFactor
    });
    const planRows = plan.rows;
    const dynamicRow = planRows.find(row => row.kind === 'dynamic');
    const estimatedAds = planRows.length;
    const dynamicCombinations = dynamicRow ? dynamicRow.combinations : 0;
    const placementMatches = targetItems
        .map(item => item.name || item.fullPath || '')
        .filter(name => PLACEMENT_SUFFIX_PATTERN.test(name));
    const templateValue = typeof templateSelect !== 'undefined' ? getLaunchReviewSelectValue(templateSelect) : null;
    const adsetValue = typeof adsetSelect !== 'undefined' ? getLaunchReviewSelectValue(adsetSelect) : null;
    const adsetData = typeof adsetSelect !== 'undefined' ? getLaunchReviewSelectData(adsetSelect) : null;
    const pageReady = typeof selectedPage !== 'undefined' && Boolean(selectedPage?.id);

    const model = {
        queuedCount,
        selectedQueuedCount,
        targetAssetCount,
        targetItems,
        isDynamic,
        estimatedAds,
        dynamicCombinations,
        planRows,
        hasDynamicPlanRow: Boolean(dynamicRow),
        dynamicSkippedCount: dynamicRow?.skippedCount || 0,
        singlePlacementVariantCount: plan.singlePlacementVariantCount,
        placementGroupCount: plan.placementGroupCount,
        headlineCount,
        primaryTextCount,
        hasTemplate: Boolean(templateValue),
        hasAdset: Boolean(adsetValue),
        adsetReadiness: getLaunchReviewAdsetReadiness(adsetData),
        hasPage: pageReady,
        placementCount: placementMatches.length
    };
    model.validationRows = getLaunchValidationRows(model);
    return model;
}

function getLaunchReviewSelectValue(select) {
    if (!select || typeof select.getValue !== 'function') return null;
    return select.getValue();
}

function getLaunchReviewSelectData(select) {
    if (!select || typeof select.getData !== 'function') return null;
    return select.getData();
}

function getLaunchReviewPlanRows({ targetEntries, isDynamic, headlineFactor, primaryTextFactor }) {
    return getLaunchReviewPlan({
        targetEntries,
        isDynamic,
        headlineFactor,
        primaryTextFactor
    }).rows;
}

function getLaunchReviewPlan({ targetEntries, isDynamic, headlineFactor, primaryTextFactor }) {
    if (!Array.isArray(targetEntries) || targetEntries.length === 0) {
        return { rows: [], placementGroupCount: 0, singlePlacementVariantCount: 0 };
    }

    if (!isDynamic) {
        return {
            rows: targetEntries.map(entry => launchReviewIndividualRow(entry, 'standard')),
            placementGroupCount: 0,
            singlePlacementVariantCount: 0
        };
    }

    const batchAdName = `Dynamic Ad - ${targetEntries.length} assets`;
    const { placementGroups, standaloneEntries, singlePlacementEntries } = getLaunchReviewPlacementPlan(targetEntries);
    const rows = placementGroups.map(group => launchReviewPlacementRow(group, batchAdName));

    if (standaloneEntries.length > 1) {
        rows.push(launchReviewDynamicRow(
            standaloneEntries,
            batchAdName,
            headlineFactor,
            primaryTextFactor
        ));
    } else {
        standaloneEntries.forEach(entry => {
            rows.push(launchReviewIndividualRow(entry, 'batch', batchAdName));
        });
    }

    return {
        rows,
        placementGroupCount: placementGroups.length,
        singlePlacementVariantCount: singlePlacementEntries.length
    };
}

function getLaunchReviewPlacementPlan(targetEntries) {
    const grouped = new Map();

    targetEntries.forEach((entry, order) => {
        const filename = getLaunchReviewFilename(entry.item);
        const parsed = parseLaunchReviewPlacement(filename);
        const plannedEntry = {
            ...entry,
            order,
            filename,
            baseName: parsed.baseName,
            placementInfo: parsed.placementInfo
        };
        const groupKey = parsed.baseName;
        if (!grouped.has(groupKey)) {
            grouped.set(groupKey, []);
        }
        grouped.get(groupKey).push(plannedEntry);
    });

    const placementGroups = [];
    const standaloneEntries = [];
    const singlePlacementEntries = [];

    grouped.forEach((entries, baseName) => {
        const placementEntries = entries.filter(entry => entry.placementInfo);
        if (placementEntries.length >= 2) {
            placementGroups.push({
                baseName,
                entries,
                placementEntries,
                firstOrder: Math.min(...entries.map(entry => entry.order))
            });
        } else {
            if (placementEntries.length === 1) {
                singlePlacementEntries.push(...placementEntries);
            }
            standaloneEntries.push(...entries);
        }
    });

    placementGroups.sort((a, b) => a.firstOrder - b.firstOrder);
    standaloneEntries.sort((a, b) => a.order - b.order);

    return { placementGroups, standaloneEntries, singlePlacementEntries };
}

function parseLaunchReviewPlacement(filename) {
    const nameWithoutExtension = stripLaunchReviewExtension(filename);
    const lowerName = nameWithoutExtension.toLowerCase();
    const pattern = LAUNCH_REVIEW_PLACEMENT_PATTERNS.find(item => lowerName.endsWith(item.suffix));

    if (!pattern) {
        return { baseName: nameWithoutExtension, placementInfo: null };
    }

    return {
        baseName: nameWithoutExtension.slice(0, -pattern.suffix.length),
        placementInfo: { aspect: pattern.aspect, suffix: pattern.suffix }
    };
}

function launchReviewIndividualRow(entry, sourceMode, overrideName) {
    const filename = getLaunchReviewFilename(entry.item);
    const appliedName = sourceMode === 'standard' ? getLaunchMatrixAppliedAdName(entry.item) : '';
    const name = overrideName || appliedName || stripLaunchReviewExtension(filename);
    const detail = sourceMode === 'batch'
        ? 'Single standalone asset in dynamic batch.'
        : (appliedName ? `CSV row ${entry.item.launchMatrixRowNumber}` : '');
    return {
        kind: 'individual',
        name,
        modeLabel: 'Individual ad',
        assetLabel: '1 asset',
        note: sourceMode === 'batch' ? filename : getLaunchReviewFileContext(entry.item),
        detail,
        assetNames: [filename]
    };
}

function getLaunchMatrixAppliedAdName(item) {
    return String(item?.launchMatrixAdName || '').trim();
}

function launchReviewPlacementRow(group, batchAdName) {
    const aspects = Array.from(new Set(
        group.placementEntries.map(entry => entry.placementInfo?.aspect).filter(Boolean)
    ));
    const extraAssetCount = group.entries.length - group.placementEntries.length;
    const noteParts = [
        `${group.baseName || 'Placement group'} group`,
        aspects.length ? `${aspects.join(', ')} placements` : '',
        extraAssetCount > 0 ? `${extraAssetCount} extra file${extraAssetCount === 1 ? '' : 's'} in group` : ''
    ].filter(Boolean);

    return {
        kind: 'placement',
        name: group.baseName || 'Placement group',
        modeLabel: 'Placement group',
        assetLabel: `${group.placementEntries.length} variants`,
        note: noteParts.join('; '),
        detail: `Ad name: ${batchAdName}`,
        assetNames: group.entries.map(entry => entry.filename)
    };
}

function launchReviewDynamicRow(entries, batchAdName, headlineFactor, primaryTextFactor) {
    const maxDynamicAssets = 10;
    const usedCount = Math.min(entries.length, maxDynamicAssets);
    const skippedCount = Math.max(0, entries.length - maxDynamicAssets);
    const combinations = usedCount * headlineFactor * primaryTextFactor;
    const note = skippedCount > 0
        ? `${skippedCount} over Meta's 10-asset cap will be skipped.`
        : `${combinations} creative combination${combinations === 1 ? '' : 's'}.`;

    return {
        kind: 'dynamic',
        name: batchAdName,
        modeLabel: 'Dynamic ad',
        assetLabel: skippedCount > 0 ? `${usedCount}/${entries.length} assets` : `${usedCount} assets`,
        note,
        detail: 'Standalone assets combined into one dynamic ad.',
        assetNames: entries.map(entry => entry.filename),
        totalAssets: entries.length,
        usedCount,
        skippedCount,
        combinations
    };
}

function getLaunchReviewFilename(item) {
    const name = item?.name || item?.fullPath || 'Untitled asset';
    return String(name).split('/').filter(Boolean).pop() || String(name);
}

function getLaunchReviewFileContext(item) {
    const source = item?.parentFolder && item.parentFolder !== 'Local' ? item.parentFolder : '';
    const type = item?.type || item?.mimeType || '';
    return [type, source].filter(Boolean).join('; ');
}

function stripLaunchReviewExtension(filename) {
    return String(filename || '').replace(/\.[^/.]+$/, '');
}

function renderLaunchReview() {
    const container = document.getElementById('launch-review-content');
    if (!container) return;

    const model = getLaunchReviewModel();

    if (model.queuedCount === 0) {
        container.innerHTML = `
            ${renderLaunchReadinessSnapshot(model)}
            <p class="text-xs text-gray-500">No queued assets to review.</p>
            ${renderLaunchMatrixPreview()}
            ${renderLaunchReviewPlan(model)}
            ${renderLaunchNamingChecks(model)}
            ${renderLaunchValidation(model)}
        `;
        return;
    }

    container.innerHTML = `
        ${renderLaunchReadinessSnapshot(model)}
        ${renderLaunchMatrixPreview()}
        ${renderLaunchReviewPlan(model)}
        ${renderLaunchNamingChecks(model)}
        ${renderLaunchValidation(model)}
    `;
}

function renderLaunchReadinessSnapshot(model) {
    const items = getLaunchReadinessSnapshotItems(model, launchMatrixPreviewState);
    return `
        <div id="launch-readiness-snapshot" class="mb-3">
            <div class="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-x-3 gap-y-2">
                ${items.map(renderLaunchReadinessSnapshotItem).join('')}
            </div>
        </div>
    `;
}

function getLaunchReadinessSnapshotItems(model, csvState) {
    const validationRows = model.validationRows || [];
    const validationCounts = getLaunchValidationCounts(validationRows);
    const setupMissing = [
        !model.hasTemplate,
        !model.hasAdset,
        !model.hasPage
    ].filter(Boolean).length;
    const namingWarnings = getLaunchNamingChecks(model.planRows || [])
        .filter(check => check.kind !== 'tokens').length;
    const csvSummary = getLaunchCsvPreviewSummary(csvState);

    return [
        {
            label: 'Assets',
            value: model.selectedQueuedCount > 0
                ? `${model.targetAssetCount}/${model.queuedCount} selected`
                : `${model.targetAssetCount} queued`,
            detail: model.selectedQueuedCount > 0 ? 'Selection only' : '',
            tone: model.targetAssetCount > 0 ? 'blue' : 'amber'
        },
        {
            label: 'Plan',
            value: `${model.estimatedAds} ad row${model.estimatedAds === 1 ? '' : 's'}`,
            detail: model.isDynamic && model.hasDynamicPlanRow
                ? `~${model.dynamicCombinations} combinations`
                : (model.isDynamic ? 'Dynamic Ad' : 'Individual ads'),
            tone: model.estimatedAds > 0 ? 'blue' : 'gray'
        },
        {
            label: 'Setup',
            value: setupMissing ? `${setupMissing} missing` : 'Ready',
            detail: 'Template, ad set, page',
            tone: setupMissing ? 'amber' : 'green'
        },
        {
            label: 'Validation',
            value: launchValidationSummary(validationRows),
            detail: validationCounts.blockers ? 'Blocks upload' : 'Current review',
            tone: validationCounts.blockers ? 'amber' : (validationCounts.advisories ? 'blue' : 'green')
        },
        {
            label: 'Naming',
            value: namingWarnings ? `${namingWarnings} advisor${namingWarnings === 1 ? 'y' : 'ies'}` : 'Clear',
            detail: 'Advisory only',
            tone: namingWarnings ? 'amber' : 'green'
        },
        csvSummary
    ];
}

function getLaunchValidationCounts(rows) {
    const safeRows = Array.isArray(rows) ? rows : [];
    return {
        blockers: safeRows.filter(row => row.status === 'blocker').length,
        advisories: safeRows.filter(row => row.status === 'advisory').length
    };
}

function getLaunchCsvPreviewSummary(state) {
    const safeState = state || { status: 'idle' };

    if (safeState.status === 'loaded') {
        const result = safeState.result || safeState;
        const issueCount = result.issues?.length || 0;
        return {
            label: 'CSV Preview',
            value: `${result.rowCount || 0} row${result.rowCount === 1 ? '' : 's'}`,
            detail: `${issueCount} issue${issueCount === 1 ? '' : 's'}; not queued`,
            tone: issueCount ? 'amber' : 'blue'
        };
    }

    if (safeState.status === 'parse-error') {
        return {
            label: 'CSV Preview',
            value: 'Parse error',
            detail: 'Not queued',
            tone: 'amber'
        };
    }

    if (safeState.status === 'empty-file') {
        return {
            label: 'CSV Preview',
            value: 'Empty CSV',
            detail: 'Not queued',
            tone: 'amber'
        };
    }

    return {
        label: 'CSV Preview',
        value: 'No CSV',
        detail: 'Not queued',
        tone: 'gray'
    };
}

function renderLaunchReadinessSnapshotItem(item) {
    const classes = {
        gray: { border: 'border-gray-300', value: 'text-gray-700' },
        blue: { border: 'border-blue-300', value: 'text-blue-700' },
        green: { border: 'border-green-300', value: 'text-green-700' },
        amber: { border: 'border-amber-300', value: 'text-amber-800' }
    };
    const cls = classes[item.tone] || classes.gray;

    return `
        <div class="min-w-0 border-l-2 ${cls.border} pl-2 py-1">
            <p class="text-[11px] font-medium text-gray-500 leading-tight">${escapeLaunchReviewHtml(item.label)}</p>
            <p class="text-xs font-semibold ${cls.value} leading-tight break-words">${escapeLaunchReviewHtml(item.value)}</p>
            ${item.detail ? `<p class="text-[11px] text-gray-500 leading-tight break-words">${escapeLaunchReviewHtml(item.detail)}</p>` : ''}
        </div>
    `;
}

function launchReviewAdvisories(model) {
    return getLaunchValidationRows(model)
        .filter(row => row.status !== 'ready')
        .map(row => ({ tone: row.status === 'blocker' ? 'amber' : 'gray', text: row.detail }));
}

function getLaunchValidationRows(model) {
    const rows = [];
    const missingSetup = [
        !model.hasTemplate ? 'Template Ad' : '',
        !model.hasAdset ? 'Target Ad Set' : '',
        !model.hasPage ? 'Publishing Page' : ''
    ].filter(Boolean);

    rows.push({
        status: missingSetup.length ? 'blocker' : 'ready',
        label: 'Setup',
        detail: missingSetup.length
            ? `${missingSetup.length} required selection${missingSetup.length === 1 ? '' : 's'} missing`
            : 'Template, ad set, and page ready',
        impact: missingSetup.length ? 'Blocks upload' : 'Ready',
        title: missingSetup.join(', ')
    });

    if (model.hasAdset && model.adsetReadiness) {
        rows.push({
            status: model.adsetReadiness.status,
            label: 'Target ad set',
            detail: model.adsetReadiness.detail,
            impact: model.adsetReadiness.impact,
            title: model.adsetReadiness.title
        });
    }

    rows.push({
        status: model.targetAssetCount > 0 ? 'ready' : 'blocker',
        label: 'Target assets',
        detail: model.targetAssetCount > 0
            ? `${model.targetAssetCount} queued asset${model.targetAssetCount === 1 ? '' : 's'} targeted`
            : 'No queued assets targeted',
        impact: model.targetAssetCount > 0 ? 'Ready' : 'Blocks upload'
    });

    if (!model.isDynamic && model.placementCount > 0) {
        rows.push({
            status: 'advisory',
            label: 'Placement suffixes',
            detail: `${model.placementCount} placement-suffixed asset${model.placementCount === 1 ? '' : 's'}`,
            impact: 'Individual ads',
            title: 'Placement suffixes are grouped only in dynamic batch mode.'
        });
    }

    if (model.isDynamic && model.singlePlacementVariantCount > 0) {
        rows.push({
            status: 'advisory',
            label: 'Single variants',
            detail: `${model.singlePlacementVariantCount} placement variant${model.singlePlacementVariantCount === 1 ? '' : 's'} without a pair`,
            impact: 'Standalone',
            title: 'Backend grouping requires at least two placement-suffixed variants with the same base name.'
        });
    }

    if (model.isDynamic && model.hasDynamicPlanRow) {
        rows.push({
            status: model.dynamicSkippedCount > 0 ? 'advisory' : 'ready',
            label: 'Dynamic asset cap',
            detail: model.dynamicSkippedCount > 0
                ? `${model.dynamicSkippedCount} standalone asset${model.dynamicSkippedCount === 1 ? '' : 's'} over limit`
                : 'No standalone assets skipped',
            impact: model.dynamicSkippedCount > 0 ? 'Will skip' : 'Ready'
        });
    }

    if (model.hasDynamicPlanRow && model.headlineCount === 0 && model.primaryTextCount === 0) {
        rows.push({
            status: 'advisory',
            label: 'Template copy',
            detail: 'No text variations entered',
            impact: 'Uses template copy'
        });
    }

    return rows;
}

function getLaunchReviewAdsetReadiness(adset, options = {}) {
    if (!adset) {
        return {
            status: 'advisory',
            detail: 'Ad set metadata not loaded yet',
            impact: 'Server check',
            title: 'Atlas will verify the selected ad set again before upload.'
        };
    }

    const label = adset.name || adset.id || 'Selected ad set';
    const unusableStatuses = new Set(['ARCHIVED', 'DELETED']);
    const adsetStatus = [
        normalizeLaunchReviewStatus(adset.status),
        normalizeLaunchReviewStatus(adset.configured_status),
        normalizeLaunchReviewStatus(adset.effective_status)
    ].find(status => unusableStatuses.has(status));

    if (adsetStatus) {
        return {
            status: 'blocker',
            detail: `${label} is ${adsetStatus.toLowerCase()}`,
            impact: 'Blocks upload',
            title: 'Choose a different target ad set in Ads Manager before uploading.'
        };
    }

    const campaign = adset.campaign || {};
    const campaignStatus = [
        normalizeLaunchReviewStatus(campaign.status),
        normalizeLaunchReviewStatus(campaign.configured_status),
        normalizeLaunchReviewStatus(campaign.effective_status)
    ].find(status => unusableStatuses.has(status));

    if (campaignStatus) {
        const campaignLabel = campaign.name || campaign.id || 'parent campaign';
        return {
            status: 'blocker',
            detail: `${label} is inside ${campaignLabel}, which is ${campaignStatus.toLowerCase()}`,
            impact: 'Blocks upload',
            title: 'Choose an ad set inside an active or paused campaign before uploading.'
        };
    }

    if (adset.end_time) {
        const endTime = parseLaunchReviewMetaDate(adset.end_time);
        if (!endTime) {
            return {
                status: 'advisory',
                detail: `${label} end date could not be read`,
                impact: 'Server check',
                title: 'Atlas will verify this ad set with Meta again before upload.'
            };
        }

        const now = parseLaunchReviewNow(options.now);
        if (endTime.getTime() <= now.getTime()) {
            return {
                status: 'blocker',
                detail: `${label} ended on ${formatLaunchReviewUtc(endTime)}`,
                impact: 'Blocks upload',
                title: 'Choose an active ad set or extend the end date in Ads Manager before uploading.'
            };
        }
    }

    const currentStatus = normalizeLaunchReviewStatus(adset.effective_status || adset.status);
    if (currentStatus === 'PAUSED' || currentStatus === 'CAMPAIGN_PAUSED' || currentStatus === 'ADSET_PAUSED') {
        return {
            status: 'ready',
            detail: `${label} is paused`,
            impact: 'Allowed',
            title: 'Paused ad sets are allowed so you can prepare ads before activating them.'
        };
    }

    return {
        status: 'ready',
        detail: `${label} verified from loaded ad set data`,
        impact: 'Ready',
        title: 'The server will verify this target ad set again before upload.'
    };
}

function parseLaunchReviewNow(value) {
    if (value && typeof value.getTime === 'function') {
        const timestamp = value.getTime();
        if (!Number.isNaN(timestamp)) return new Date(timestamp);
    }
    return new Date();
}

function normalizeLaunchReviewStatus(value) {
    return String(value || '').trim().toUpperCase();
}

function parseLaunchReviewMetaDate(value) {
    if (!value) return null;
    const raw = String(value).trim();
    const candidates = [raw];
    if (raw.endsWith('Z')) candidates.push(raw.slice(0, -1) + '+00:00');
    if (/[+-]\d{4}$/.test(raw)) {
        candidates.push(`${raw.slice(0, -2)}:${raw.slice(-2)}`);
    }

    for (const candidate of candidates) {
        const parsed = new Date(candidate);
        if (!Number.isNaN(parsed.getTime())) return parsed;
    }
    return null;
}

function formatLaunchReviewUtc(date) {
    const pad = value => String(value).padStart(2, '0');
    return [
        date.getUTCFullYear(),
        '-',
        pad(date.getUTCMonth() + 1),
        '-',
        pad(date.getUTCDate()),
        ' ',
        pad(date.getUTCHours()),
        ':',
        pad(date.getUTCMinutes()),
        ' UTC'
    ].join('');
}

function renderLaunchMatrixPreview() {
    const state = launchMatrixPreviewState || { status: 'idle' };

    return `
        <div id="launch-matrix-preview" class="mt-3 pt-3 border-t border-gray-200">
            <input id="launch-matrix-csv-input" type="file" accept=".csv" class="hidden" onchange="handleLaunchMatrixCsvFile(event)">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                <div class="flex flex-wrap items-center gap-2 min-w-0">
                    <p class="text-xs font-semibold text-gray-700">CSV Matrix Preview</p>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-gray-100 text-gray-700">Read-only</span>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-blue-100 text-blue-700">Not queued</span>
                </div>
                ${renderLaunchMatrixChooseButton(state)}
            </div>
            <div class="flex flex-wrap items-start justify-between gap-2 mb-2">
                <p class="text-[11px] text-gray-500">Preview only. CSV rows are not queued and will not launch from here.</p>
                <button
                    type="button"
                    onclick="downloadLaunchMatrixTemplateCsv()"
                    class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border border-gray-200 text-[11px] font-medium text-gray-600 bg-white hover:bg-gray-50"
                    aria-label="Download template CSV"
                    title="Download template CSV"
                >
                    <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v10m0 0l-4-4m4 4l4-4M4 20h16"/>
                    </svg>
                    Template CSV
                </button>
            </div>
            ${renderLaunchMatrixPreviewBody(state)}
        </div>
    `;
}

function renderLaunchMatrixChooseButton(state) {
    if (state.status === 'loaded') {
        const result = state.result || state;
        const applyPlan = getLaunchMatrixQueueApplyPlan(result);
        const applyEnabled = applyPlan.matchedCount > 0;
        return `
            <div class="flex items-center gap-2">
                <button
                    type="button"
                    onclick="applyLaunchMatrixToQueue()"
                    class="inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[11px] font-medium transition ${applyEnabled ? 'border-green-300 text-green-700 bg-green-50 hover:bg-green-100' : 'border-gray-200 text-gray-400 bg-gray-100 cursor-not-allowed'}"
                    ${applyEnabled ? '' : 'disabled'}
                    title="${applyEnabled ? 'Apply matched CSV ad names to queued assets' : 'No queued assets matched this CSV'}"
                >
                    Apply names
                </button>
                <button type="button" onclick="clearLaunchMatrixCsvPreview()" class="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-gray-300 text-[11px] font-medium text-gray-700 bg-white hover:bg-gray-50">
                    Clear CSV
                </button>
            </div>
        `;
    }

    const label = state.status === 'parse-error' || state.status === 'empty-file'
        ? 'Choose another CSV'
        : 'Choose CSV';
    return `
        <button type="button" onclick="chooseLaunchMatrixCsv()" class="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-gray-300 text-[11px] font-medium text-gray-700 bg-white hover:bg-gray-50">
            ${escapeLaunchReviewHtml(label)}
        </button>
    `;
}

function renderLaunchMatrixPreviewBody(state) {
    if (state.status === 'parse-error') {
        return `
            <div class="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs">
                <p class="font-medium text-amber-800">CSV could not be previewed</p>
                <p class="mt-1 text-amber-700">${escapeLaunchReviewHtml(state.detail || 'Choose another CSV.')}</p>
            </div>
        `;
    }

    if (state.status === 'empty-file') {
        return `
            <div class="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs">
                <p class="font-medium text-amber-800">CSV file is empty</p>
                <p class="mt-1 text-amber-700">${escapeLaunchReviewHtml(state.detail || 'No header row or data rows found.')}</p>
            </div>
        `;
    }

    if (state.status !== 'loaded') {
        return '<p class="text-xs text-gray-500">No CSV selected.</p>';
    }

    const result = state.result || state;
    return `
        <div class="space-y-2">
            <div class="flex flex-wrap items-center gap-2">
                ${launchMatrixStatChip(`Rows ${result.rowCount}`, 'gray')}
                ${launchMatrixStatChip(`Columns ${result.columnCount}`, 'gray')}
                ${launchMatrixStatChip(`Detected ${result.detectedFields.length}`, result.detectedFields.length ? 'blue' : 'amber')}
                ${launchMatrixStatChip(`Issues ${result.issues.length}`, result.issues.length ? 'amber' : 'green')}
            </div>
            <p class="text-[11px] text-gray-500 truncate" title="${escapeLaunchReviewHtml(result.fileName)}">${escapeLaunchReviewHtml(result.fileName)}</p>
            ${renderLaunchMatrixDetectedColumns(result)}
            ${renderLaunchMatrixIdSignals(result)}
            ${renderLaunchMatrixQueueApply(result)}
            ${renderLaunchMatrixIssues(result)}
            ${renderLaunchMatrixPreviewRows(result)}
        </div>
    `;
}

function launchMatrixStatChip(label, tone) {
    const classes = {
        gray: 'bg-gray-100 text-gray-700',
        blue: 'bg-blue-100 text-blue-700',
        green: 'bg-green-100 text-green-700',
        amber: 'bg-amber-100 text-amber-800'
    };
    return `<span class="px-2 py-0.5 rounded-full text-[11px] font-medium ${classes[tone] || classes.gray}">${escapeLaunchReviewHtml(label)}</span>`;
}

function renderLaunchMatrixDetectedColumns(result) {
    const detected = result.detectedFields.map(field => `
        <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-green-100 text-green-700" title="${escapeLaunchReviewHtml(field.header)}">
            ${escapeLaunchReviewHtml(field.label)}
        </span>
    `).join('');
    const unmatched = result.unmatchedHeaders.length
        ? `
            <div class="flex flex-wrap items-center gap-1">
                <span class="text-[11px] font-medium text-gray-500">Not detected</span>
                ${result.unmatchedHeaders.slice(0, 8).map(header => `
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-gray-100 text-gray-600">${escapeLaunchReviewHtml(header)}</span>
                `).join('')}
                ${result.unmatchedHeaders.length > 8 ? `<span class="text-[11px] text-gray-500">+${result.unmatchedHeaders.length - 8} more</span>` : ''}
            </div>
        `
        : '';

    return `
        <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-1">
                <span class="text-[11px] font-medium text-gray-500">Detected columns</span>
                ${detected || '<span class="text-[11px] text-amber-700">None</span>'}
            </div>
            ${unmatched}
        </div>
    `;
}

function renderLaunchMatrixIdSignals(result) {
    const signals = result.idSignals || {
        rowCount: result.rowCount || 0,
        hasPostIdColumn: false,
        hasCreativeIdColumn: false,
        postIdRows: 0,
        creativeIdRows: 0
    };
    const signalChips = [];

    if (signals.hasPostIdColumn) {
        signalChips.push(launchMatrixStatChip(`Post ID rows ${signals.postIdRows}/${signals.rowCount}`, 'blue'));
    }
    if (signals.hasCreativeIdColumn) {
        signalChips.push(launchMatrixStatChip(`Creative ID rows ${signals.creativeIdRows}/${signals.rowCount}`, 'blue'));
    }
    if (!signalChips.length) {
        signalChips.push('<span class="text-[11px] text-gray-500">No Post ID or Creative ID columns detected</span>');
    }

    return `
        <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-1">
                <span class="text-[11px] font-medium text-gray-500">Existing ID signals</span>
                ${signalChips.join('')}
            </div>
            <p class="text-[11px] text-gray-500">Preview only. These IDs are not used by upload.</p>
        </div>
    `;
}

function renderLaunchMatrixQueueApply(result) {
    const plan = getLaunchMatrixQueueApplyPlan(result);
    const appliedCount = getLaunchMatrixAppliedQueueCount();
    const warningRows = [
        plan.missingNameRows.length ? `${plan.missingNameRows.length} row${plan.missingNameRows.length === 1 ? '' : 's'} missing ad name` : '',
        plan.unmatchedRows.length ? `${plan.unmatchedRows.length} row${plan.unmatchedRows.length === 1 ? '' : 's'} not matched to queued assets` : '',
        plan.duplicateRows.length ? `${plan.duplicateRows.length} duplicate row${plan.duplicateRows.length === 1 ? '' : 's'} skipped` : '',
        plan.ambiguousRows.length ? `${plan.ambiguousRows.length} ambiguous match${plan.ambiguousRows.length === 1 ? '' : 'es'} skipped` : ''
    ].filter(Boolean);
    const dynamicNote = typeof isDynamicAdMode === 'function' && isDynamicAdMode()
        ? '<p class="text-[11px] text-amber-700">Applied names are used for individual ads. Dynamic Ad uploads still use one batch name.</p>'
        : '';

    return `
        <div class="rounded-md border border-green-100 bg-green-50 px-3 py-2 text-xs text-green-800 space-y-1">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="font-medium">Apply to Queue</p>
                <div class="flex flex-wrap items-center gap-1">
                    ${launchMatrixStatChip(`Matches ${plan.matchedCount}`, plan.matchedCount ? 'green' : 'amber')}
                    ${appliedCount ? launchMatrixStatChip(`Applied ${appliedCount}`, 'blue') : ''}
                </div>
            </div>
            <p class="text-[11px] text-green-700">Applies ad names only by matching CSV creative source filenames to queued assets. Copy, CTA, URL, Post ID, and Creative ID stay preview-only.</p>
            ${dynamicNote}
            ${warningRows.length ? `<p class="text-[11px] text-amber-700">${escapeLaunchReviewHtml(warningRows.slice(0, LAUNCH_MATRIX_APPLY_WARNING_VISIBLE_LIMIT).join('; '))}${warningRows.length > LAUNCH_MATRIX_APPLY_WARNING_VISIBLE_LIMIT ? '; more issues hidden' : ''}.</p>` : ''}
        </div>
    `;
}

function renderLaunchMatrixIssues(result) {
    if (!result.issues.length) {
        return '<p class="text-[11px] text-gray-500">No preview issues found.</p>';
    }

    return `
        <div class="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            <p class="font-medium">${result.issues.length} preview issue${result.issues.length === 1 ? '' : 's'}</p>
            <ul class="mt-1 space-y-1">
                ${result.issues.slice(0, 5).map(issue => `<li>${escapeLaunchReviewHtml(issue.label)}: ${escapeLaunchReviewHtml(issue.detail)}</li>`).join('')}
                ${result.issues.length > 5 ? `<li>${result.issues.length - 5} more issue${result.issues.length - 5 === 1 ? '' : 's'} scanned across all rows.</li>` : ''}
            </ul>
        </div>
    `;
}

function renderLaunchMatrixPreviewRows(result) {
    const desktopRows = result.previewRows.slice(0, LAUNCH_MATRIX_PREVIEW_ROW_LIMIT);
    const mobileRows = result.previewRows.slice(0, LAUNCH_MATRIX_MOBILE_PREVIEW_ROW_LIMIT);
    const rowNote = result.rowCount > LAUNCH_MATRIX_PREVIEW_ROW_LIMIT
        ? `Showing ${LAUNCH_MATRIX_PREVIEW_ROW_LIMIT} of ${result.rowCount} rows.`
        : `Showing ${result.rowCount} row${result.rowCount === 1 ? '' : 's'}.`;

    return `
        <div>
            <div class="flex items-center justify-between gap-2 mb-1">
                <p class="text-[11px] font-medium text-gray-500">Preview rows</p>
                <p class="text-[11px] text-gray-500">${escapeLaunchReviewHtml(rowNote)}</p>
            </div>
            <div class="hidden md:block space-y-1 max-h-56 overflow-y-auto pr-1">
                ${desktopRows.map(renderLaunchMatrixDesktopRow).join('')}
            </div>
            <div class="md:hidden space-y-1 max-h-56 overflow-y-auto pr-1">
                ${mobileRows.map(renderLaunchMatrixMobileRow).join('')}
            </div>
        </div>
    `;
}

function renderLaunchMatrixDesktopRow(row) {
    return `
        <div class="rounded-md border border-gray-200 bg-white px-2 py-2 text-xs">
            <div class="grid grid-cols-[3.25rem_minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)_5rem] gap-2 items-center">
                <p class="font-medium text-gray-700">Row ${row.rowNumber}</p>
                <p class="text-gray-800 truncate">${escapeLaunchReviewHtml(row.adName || 'Untitled')}</p>
                <p class="text-gray-600 truncate">${escapeLaunchReviewHtml(row.creativeSource || 'No creative')}</p>
                <p class="text-gray-500 truncate">${escapeLaunchReviewHtml(row.primaryText || row.headline || 'No copy')}</p>
                <p class="${row.issues.length ? 'text-amber-700' : 'text-gray-500'} truncate">${row.issues.length ? `${row.issues.length} issue${row.issues.length === 1 ? '' : 's'}` : 'No issues'}</p>
            </div>
        </div>
    `;
}

function renderLaunchMatrixMobileRow(row) {
    return `
        <div class="rounded-md border border-gray-200 bg-white px-2 py-2 text-xs space-y-1">
            <div class="flex items-start justify-between gap-2">
                <p class="font-medium text-gray-800">Row ${row.rowNumber}</p>
                <span class="${row.issues.length ? 'text-amber-700' : 'text-gray-500'}">${row.issues.length ? `${row.issues.length} issue${row.issues.length === 1 ? '' : 's'}` : 'No issues'}</span>
            </div>
            <p class="text-gray-700 break-words">Ad name: ${escapeLaunchReviewHtml(row.adName || 'Untitled')}</p>
            <p class="text-gray-600 break-words">Creative: ${escapeLaunchReviewHtml(row.creativeSource || 'No creative')}</p>
            <p class="text-gray-500 break-words">Primary text: ${escapeLaunchReviewHtml(row.primaryText || row.headline || 'No copy')}</p>
        </div>
    `;
}

function renderLaunchReviewPlan(model) {
    const rows = model.planRows || [];
    const isBlocked = !model.hasTemplate || !model.hasAdset || !model.hasPage;
    const canExport = rows.length > 0;

    return `
        <div class="mt-3 pt-3 border-t border-gray-200">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                <p class="text-xs font-semibold text-gray-700">Launch Plan</p>
                <div class="flex items-center gap-2 flex-shrink-0">
                    <span class="text-[11px] text-gray-500">${rows.length} row${rows.length === 1 ? '' : 's'}</span>
                    <button
                        type="button"
                        class="inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[11px] font-medium transition ${canExport ? 'border-gray-300 text-gray-700 bg-white hover:bg-gray-50' : 'border-gray-200 text-gray-400 bg-gray-100 cursor-not-allowed'}"
                        aria-label="Export Launch Plan CSV"
                        title="${canExport ? 'Export Launch Plan CSV' : 'No Launch Plan rows to export'}"
                        ${canExport ? 'onclick="exportLaunchPlanCsv()"' : 'disabled'}
                    >
                        <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v10m0 0l-4-4m4 4l4-4M4 20h16"/>
                        </svg>
                        <span class="hidden sm:inline">Export CSV</span>
                        <span class="sm:hidden">CSV</span>
                    </button>
                </div>
            </div>
            ${rows.length === 0
                ? '<p class="text-xs text-gray-500">No planned rows.</p>'
                : `
                    ${isBlocked ? '<p class="text-xs text-amber-700 mb-2">Blocked until setup is ready.</p>' : ''}
                    <div class="space-y-1 max-h-72 overflow-y-auto pr-1">
                        ${rows.map((row, index) => renderLaunchPlanRow(row, index)).join('')}
                    </div>
                    <p class="mt-2 text-[11px] text-gray-500">Read-only preview of current Upload All behavior.</p>
                `
            }
        </div>
    `;
}

function renderLaunchNamingChecks(model) {
    const checks = getLaunchNamingChecks(model.planRows || []);
    const visibleChecks = checks.slice(0, LAUNCH_NAMING_CHECK_VISIBLE_LIMIT);
    const hiddenCount = Math.max(0, checks.length - visibleChecks.length);

    return `
        <div id="launch-naming-checks" class="mt-3 pt-3 border-t border-gray-200">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                <div class="flex flex-wrap items-center gap-2 min-w-0">
                    <p class="text-xs font-semibold text-gray-700">Naming Checks</p>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-gray-100 text-gray-700">Read-only</span>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium bg-blue-100 text-blue-700">Advisory only</span>
                </div>
                <span class="text-[11px] text-gray-500">${checks.length} advisor${checks.length === 1 ? 'y' : 'ies'}</span>
            </div>
            <p class="text-[11px] text-gray-500 mb-2">Advisory only. Upload uses the Launch Plan names unchanged.</p>
            ${visibleChecks.length === 0
                ? '<div class="rounded-md border border-gray-200 bg-white px-2 py-2 text-xs text-gray-500">No naming advisories.</div>'
                : `
                    <div class="space-y-1 max-h-48 overflow-y-auto pr-1">
                        ${visibleChecks.map(renderLaunchNamingCheckRow).join('')}
                        ${hiddenCount > 0 ? `<p class="text-[11px] text-gray-500 px-1">+${hiddenCount} more</p>` : ''}
                    </div>
                `
            }
        </div>
    `;
}

function getLaunchNamingChecks(planRows) {
    if (!Array.isArray(planRows) || planRows.length === 0) return [];

    const checks = [];
    const nameGroups = new Map();

    planRows.forEach((row, index) => {
        const name = String(row?.name || '').trim();
        const key = name.toLowerCase();
        if (!key) return;
        if (!nameGroups.has(key)) nameGroups.set(key, []);
        nameGroups.get(key).push({ row, index });
    });

    nameGroups.forEach(group => {
        if (group.length <= 1) return;
        checks.push({
            kind: 'duplicate',
            label: 'Duplicate planned names',
            detail: `${group.length} rows share "${group[0].row.name}".`,
            tokens: ['{asset_base}', '{date}']
        });
    });

    planRows.forEach((row, index) => {
        const name = String(row?.name || '').trim();
        if (isGenericLaunchPlanName(name)) {
            checks.push({
                kind: 'generic',
                label: 'Generic planned name',
                detail: `Row ${index + 1}: ${name || 'Untitled asset'}.`,
                tokens: getLaunchNamingTokens(row)
            });
        }
    });

    if (checks.length === 0) {
        const tokenSet = new Set();
        planRows.forEach(row => {
            getLaunchNamingTokens(row).forEach(token => tokenSet.add(token));
        });
        const tokens = Array.from(tokenSet).slice(0, 3);
        if (tokens.length) {
            checks.push({
                kind: 'tokens',
                label: 'Suggested naming tokens',
                detail: 'Use these as future naming-rule hints.',
                tokens
            });
        }
    }

    return checks;
}

function isGenericLaunchPlanName(name) {
    return !name
        || /^untitled asset$/i.test(name)
        || /^placement group$/i.test(name)
        || /^dynamic ad - \d+ assets?$/i.test(name);
}

function getLaunchNamingTokens(row) {
    const tokens = new Set(['{asset_base}', '{date}']);
    if (row?.kind === 'placement' || hasPlacementLikeAsset(row)) {
        tokens.add('{placement}');
    }
    return Array.from(tokens);
}

function hasPlacementLikeAsset(row) {
    return (row?.assetNames || []).some(name => PLACEMENT_SUFFIX_PATTERN.test(String(name || '')));
}

function renderLaunchNamingCheckRow(check) {
    const tone = check.kind === 'tokens' ? 'text-blue-700 bg-blue-50 border-blue-100' : 'text-amber-800 bg-amber-50 border-amber-100';
    return `
        <div class="rounded-md border ${tone} px-2 py-2 text-xs">
            <div class="md:grid md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] md:gap-2 md:items-start space-y-1 md:space-y-0">
                <div class="min-w-0">
                    <p class="font-medium truncate">${escapeLaunchReviewHtml(check.label)}</p>
                    <p class="text-[11px] opacity-90 break-words">${escapeLaunchReviewHtml(check.detail)}</p>
                </div>
                <div class="flex flex-wrap gap-1">
                    ${(check.tokens || []).map(token => `
                        <span class="px-1.5 py-0.5 rounded bg-white/70 text-[11px] font-medium">${escapeLaunchReviewHtml(token)}</span>
                    `).join('')}
                </div>
            </div>
        </div>
    `;
}

function getLaunchPlanCsvRows(model) {
    const readiness = (!model.hasTemplate || !model.hasAdset || !model.hasPage)
        ? 'Blocked'
        : 'Ready';
    const validationSummary = launchValidationSummary(model.validationRows || []);

    return (model.planRows || []).map((row, index) => ({
        row: index + 1,
        type: row.kind,
        name: row.name,
        assets: (row.assetNames || []).join('\n'),
        asset_count: row.assetNames?.length || '',
        mode: row.modeLabel,
        notes: [row.detail, row.note].filter(Boolean).join(' | '),
        readiness,
        validation_summary: validationSummary
    }));
}

function launchPlanRowsToCsv(rows) {
    const headers = [
        'row',
        'type',
        'name',
        'assets',
        'asset_count',
        'mode',
        'notes',
        'readiness',
        'validation_summary'
    ];
    const lines = [headers.join(',')];

    rows.forEach(row => {
        lines.push(headers.map(header => escapeLaunchPlanCsvCell(row[header])).join(','));
    });

    return `${lines.join('\n')}\n`;
}

function escapeLaunchPlanCsvCell(value) {
    const text = String(value == null ? '' : value);
    if (/[",\n\r]/.test(text)) {
        return `"${text.replace(/"/g, '""')}"`;
    }
    return text;
}

function exportLaunchPlanCsv() {
    const model = getLaunchReviewModel();
    const rows = getLaunchPlanCsvRows(model);
    if (rows.length === 0) return;

    const csv = launchPlanRowsToCsv(rows);
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-');
    link.href = url;
    link.download = `launch-plan-${timestamp}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}

function chooseLaunchMatrixCsv() {
    const input = document.getElementById('launch-matrix-csv-input');
    if (input) input.click();
}

function clearLaunchMatrixCsvPreview() {
    launchMatrixPreviewState = { status: 'idle' };
    if (typeof window !== 'undefined') {
        window.launchMatrixPreviewState = launchMatrixPreviewState;
    }
    clearLaunchMatrixQueueNames({ silent: true });
    const input = document.getElementById('launch-matrix-csv-input');
    if (input) input.value = '';
    renderLaunchReview();
}

function applyLaunchMatrixToQueue() {
    const state = getLaunchMatrixPreviewState();
    const result = state.result || state;
    if (state.status !== 'loaded') {
        if (typeof showToast === 'function') {
            showToast('Choose a CSV before applying names to the queue.', 'warning', 5000);
        }
        return;
    }

    const plan = getLaunchMatrixQueueApplyPlan(result);
    clearLaunchMatrixQueueNames({ silent: true, render: false });

    if (plan.matchedCount === 0) {
        if (typeof renderQueue === 'function') renderQueue();
        renderLaunchReview();
        if (typeof showToast === 'function') {
            showToast('No queued assets matched the CSV creative source filenames.', 'warning', 7000);
        }
        return;
    }

    plan.matchedRows.forEach(match => {
        const item = uploadQueue[match.queueIndex];
        if (!item || item.status !== 'queued') return;
        item.launchMatrixAdName = match.adName;
        item.launchMatrixRowNumber = match.rowNumber;
        item.launchMatrixCreativeSource = match.creativeSource;
    });

    if (typeof renderQueue === 'function') renderQueue();
    renderLaunchReview();

    if (typeof showToast === 'function') {
        const skippedCount = plan.unmatchedRows.length + plan.missingNameRows.length + plan.duplicateRows.length + plan.ambiguousRows.length;
        const type = skippedCount ? 'warning' : 'success';
        const detail = skippedCount ? ` ${skippedCount} CSV row${skippedCount === 1 ? '' : 's'} skipped.` : '';
        showToast(`Applied CSV ad names to ${plan.matchedCount} queued asset${plan.matchedCount === 1 ? '' : 's'}.${detail}`, type, 7000);
    }
}

function getLaunchMatrixPreviewState() {
    if (
        typeof window !== 'undefined'
        && window.launchMatrixPreviewState
        && window.launchMatrixPreviewState !== launchMatrixPreviewState
    ) {
        return window.launchMatrixPreviewState;
    }
    return launchMatrixPreviewState || { status: 'idle' };
}

function clearLaunchMatrixQueueNames(options = {}) {
    let cleared = 0;
    const queueItems = typeof uploadQueue !== 'undefined' ? uploadQueue : [];
    queueItems.forEach(item => {
        if (!item?.launchMatrixAdName) return;
        delete item.launchMatrixAdName;
        delete item.launchMatrixRowNumber;
        delete item.launchMatrixCreativeSource;
        cleared += 1;
    });

    if (options.render !== false && cleared > 0 && typeof renderQueue === 'function') renderQueue();
    if (!options.silent && typeof showToast === 'function') {
        showToast(`Cleared CSV ad names from ${cleared} queued asset${cleared === 1 ? '' : 's'}.`, 'info', 5000);
    }
}

function handleLaunchMatrixCsvFile(event) {
    const file = event?.target?.files?.[0];
    if (!file) return;

    if (!file.name.toLowerCase().endsWith('.csv')) {
        launchMatrixPreviewState = launchMatrixPreviewFailure('parse-error', file.name, 'Choose a .csv file.');
        if (typeof window !== 'undefined') {
            window.launchMatrixPreviewState = launchMatrixPreviewState;
        }
        renderLaunchReview();
        return;
    }

    if (file.size > LAUNCH_MATRIX_MAX_FILE_BYTES) {
        launchMatrixPreviewState = launchMatrixPreviewFailure('parse-error', file.name, 'File is larger than 2 MB.');
        if (typeof window !== 'undefined') {
            window.launchMatrixPreviewState = launchMatrixPreviewState;
        }
        renderLaunchReview();
        return;
    }

    const reader = new FileReader();
    reader.onload = () => {
        launchMatrixPreviewState = buildLaunchMatrixPreview(file.name, String(reader.result || ''));
        if (typeof window !== 'undefined') {
            window.launchMatrixPreviewState = launchMatrixPreviewState;
        }
        renderLaunchReview();
    };
    reader.onerror = () => {
        launchMatrixPreviewState = launchMatrixPreviewFailure('parse-error', file.name, 'The file could not be read.');
        if (typeof window !== 'undefined') {
            window.launchMatrixPreviewState = launchMatrixPreviewState;
        }
        renderLaunchReview();
    };
    reader.readAsText(file);
}

function downloadLaunchMatrixTemplateCsv() {
    const csv = getLaunchMatrixTemplateCsv();
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'bulk-uploadr-template.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}

function getLaunchMatrixTemplateCsv() {
    const sampleRows = [
        {
            ad_name: 'Example image ad',
            creative_source: 'creative-image.jpg',
            primary_text: 'Write primary text here',
            headline: 'Example headline',
            destination_url: 'https://example.com',
            cta: 'LEARN_MORE',
            ad_set: 'Example ad set',
            campaign: 'Example campaign',
            post_id: '',
            placement_group: 'example_group'
        },
        {
            ad_name: 'Example video ad',
            creative_source: 'creative-video.mp4',
            primary_text: 'Write another primary text here',
            headline: 'Second headline',
            destination_url: 'https://example.com/shop',
            cta: 'SHOP_NOW',
            ad_set: 'Example ad set',
            campaign: 'Example campaign',
            post_id: '',
            placement_group: ''
        }
    ];

    return launchMatrixRowsToCsv(sampleRows);
}

function launchMatrixRowsToCsv(rows) {
    const lines = [LAUNCH_MATRIX_TEMPLATE_COLUMNS.join(',')];
    rows.forEach(row => {
        lines.push(LAUNCH_MATRIX_TEMPLATE_COLUMNS
            .map(column => escapeLaunchPlanCsvCell(row[column]))
            .join(','));
    });
    return `${lines.join('\n')}\n`;
}

function buildLaunchMatrixPreview(fileName, csvText) {
    let parsedRows;
    try {
        parsedRows = parseLaunchMatrixCsv(csvText);
    } catch (error) {
        return launchMatrixPreviewFailure('parse-error', fileName, error.message || 'Malformed CSV.');
    }

    if (!parsedRows.length) {
        return launchMatrixPreviewFailure('empty-file', fileName, 'No header row or data rows found.');
    }

    const headers = parsedRows[0].map((header, index) => {
        const trimmed = stripLaunchMatrixBom(header).trim();
        return trimmed || `Column ${index + 1}`;
    });
    if (!headers.some(header => header.trim())) {
        return launchMatrixPreviewFailure('empty-file', fileName, 'No header row found.');
    }

    const dataRows = parsedRows.slice(1)
        .filter(row => row.some(cell => String(cell || '').trim()))
        .map((cells, index) => ({
            rowNumber: index + 1,
            cells
        }));

    if (!dataRows.length) {
        return launchMatrixPreviewFailure('empty-file', fileName, 'No data rows found.');
    }

    const detection = detectLaunchMatrixColumns(headers);
    const rowIssues = dataRows.map(() => []);
    const issues = getLaunchMatrixValidationIssues(dataRows, detection.detectedColumns, rowIssues);
    const idSignals = getLaunchMatrixIdSignals(dataRows, headers);
    const applyRows = getLaunchMatrixApplyRows(dataRows, detection.detectedColumns);
    const previewRows = dataRows.slice(0, LAUNCH_MATRIX_PREVIEW_ROW_LIMIT).map((row, index) => (
        buildLaunchMatrixPreviewRow(row, detection.detectedColumns, rowIssues[index])
    ));

    return {
        status: 'loaded',
        fileName,
        rowCount: dataRows.length,
        columnCount: headers.length,
        detectedColumns: detection.detectedColumns,
        detectedFields: detection.detectedFields,
        unmatchedHeaders: detection.unmatchedHeaders,
        idSignals,
        issues,
        applyRows,
        previewRows
    };
}

function launchMatrixPreviewFailure(status, fileName, detail) {
    return { status, fileName, detail };
}

function parseLaunchMatrixCsv(csvText) {
    const text = stripLaunchMatrixBom(String(csvText || ''));
    if (!text.trim()) return [];

    const rows = [];
    let row = [];
    let cell = '';
    let inQuotes = false;

    for (let index = 0; index < text.length; index += 1) {
        const char = text[index];

        if (inQuotes) {
            if (char === '"') {
                if (text[index + 1] === '"') {
                    cell += '"';
                    index += 1;
                } else {
                    inQuotes = false;
                }
            } else {
                cell += char;
            }
            continue;
        }

        if (char === '"') {
            if (cell.trim() === '') {
                inQuotes = true;
                cell = cell.trimStart();
            } else {
                cell += char;
            }
        } else if (char === ',') {
            row.push(cell);
            cell = '';
        } else if (char === '\n') {
            row.push(cell);
            rows.push(row);
            row = [];
            cell = '';
        } else if (char === '\r') {
            row.push(cell);
            rows.push(row);
            row = [];
            cell = '';
            if (text[index + 1] === '\n') index += 1;
        } else {
            cell += char;
        }
    }

    if (inQuotes) {
        throw new Error('Unclosed quoted field.');
    }

    row.push(cell);
    rows.push(row);

    return rows.filter((candidate, index) => index === 0 || candidate.some(value => String(value || '').trim()));
}

function detectLaunchMatrixColumns(headers) {
    const detectedColumns = {};
    const matchedIndices = new Set();

    headers.forEach((header, index) => {
        const normalized = normalizeLaunchMatrixHeader(header);
        const definition = LAUNCH_MATRIX_COLUMN_DEFINITIONS.find(item => item.normalizedSynonyms.includes(normalized));
        if (!definition || detectedColumns[definition.key]) return;

        detectedColumns[definition.key] = {
            key: definition.key,
            label: definition.label,
            header,
            index
        };
        matchedIndices.add(index);
    });

    const detectedFields = LAUNCH_MATRIX_COLUMN_DEFINITIONS
        .filter(definition => detectedColumns[definition.key])
        .map(definition => detectedColumns[definition.key]);
    const unmatchedHeaders = headers.filter((header, index) => (
        header && !matchedIndices.has(index) && normalizeLaunchMatrixHeader(header) !== 'creative_id'
    ));

    return { detectedColumns, detectedFields, unmatchedHeaders };
}

function getLaunchMatrixIdSignals(dataRows, headers) {
    const normalizedHeaders = headers.map(normalizeLaunchMatrixHeader);
    const postIdIndex = normalizedHeaders.indexOf('post_id');
    const creativeIdIndex = normalizedHeaders.indexOf('creative_id');
    const rowCount = dataRows.length;
    const countRowsWithValue = index => (
        index < 0 ? 0 : dataRows.filter(row => String(row.cells[index] == null ? '' : row.cells[index]).trim()).length
    );

    return {
        rowCount,
        hasPostIdColumn: postIdIndex >= 0,
        hasCreativeIdColumn: creativeIdIndex >= 0,
        postIdRows: countRowsWithValue(postIdIndex),
        creativeIdRows: countRowsWithValue(creativeIdIndex)
    };
}

function getLaunchMatrixValidationIssues(dataRows, detectedColumns, rowIssues) {
    const issues = [];
    const detectedCount = Object.keys(detectedColumns).length;

    if (detectedCount === 0) {
        issues.push({ label: 'No recognized columns', detail: 'No supported launch-planning headers were detected.' });
    }

    if (!detectedColumns.creative_source) {
        issues.push({ label: 'Missing creative source column', detail: 'Add a creative, asset, file, filename, image, video, or media column.' });
    } else {
        const missingRows = [];
        dataRows.forEach((row, index) => {
            if (!getLaunchMatrixCell(row, detectedColumns.creative_source)) {
                missingRows.push(row.rowNumber);
                rowIssues[index].push('Missing creative');
            }
        });
        if (missingRows.length) {
            issues.push({
                label: 'Rows missing creative source',
                detail: `${missingRows.length} row${missingRows.length === 1 ? '' : 's'} missing creative source.`
            });
        }
    }

    addLaunchMatrixDuplicateNameIssues(dataRows, detectedColumns, rowIssues, issues);
    addLaunchMatrixUrlIssues(dataRows, detectedColumns, rowIssues, issues);
    addLaunchMatrixCtaIssues(dataRows, detectedColumns, rowIssues, issues);

    return issues;
}

function getLaunchMatrixApplyRows(dataRowsOrResult, detectedColumns) {
    if (!Array.isArray(dataRowsOrResult) && Array.isArray(dataRowsOrResult?.applyRows)) {
        return dataRowsOrResult.applyRows;
    }

    const dataRows = Array.isArray(dataRowsOrResult) ? dataRowsOrResult : [];
    if (!detectedColumns?.creative_source || !detectedColumns?.ad_name) return [];

    return dataRows.map(row => {
        const creativeSource = getLaunchMatrixCell(row, detectedColumns.creative_source);
        const adName = getLaunchMatrixCell(row, detectedColumns.ad_name);
        return {
            rowNumber: row.rowNumber,
            creativeSource,
            creativeKey: normalizeLaunchMatrixAssetKey(creativeSource),
            adName
        };
    });
}

function getLaunchMatrixQueueApplyPlan(result, queueItems) {
    const safeResult = result || {};
    const rows = getLaunchMatrixApplyRows(safeResult);
    const items = Array.isArray(queueItems)
        ? queueItems
        : (typeof uploadQueue !== 'undefined' ? uploadQueue : []);
    const queueLookup = getLaunchMatrixQueueLookup(items);
    const rawMatches = [];
    const unmatchedRows = [];
    const missingNameRows = [];
    const ambiguousRows = [];

    rows.forEach(row => {
        if (!row.adName) {
            missingNameRows.push(row);
            return;
        }

        const matchesByIndex = new Map();
        getLaunchMatrixAssetLookupKeys(row.creativeSource).forEach(key => {
            (queueLookup.get(key) || []).forEach(match => {
                matchesByIndex.set(match.index, match);
            });
        });

        const matches = Array.from(matchesByIndex.values());
        if (matches.length === 1) {
            rawMatches.push({
                ...row,
                queueIndex: matches[0].index,
                queueItem: matches[0].item
            });
        } else if (matches.length > 1) {
            ambiguousRows.push(row);
        } else {
            unmatchedRows.push(row);
        }
    });

    const matchGroups = new Map();
    rawMatches.forEach(match => {
        if (!matchGroups.has(match.queueIndex)) matchGroups.set(match.queueIndex, []);
        matchGroups.get(match.queueIndex).push(match);
    });

    const duplicateRows = [];
    const matchedRows = [];
    matchGroups.forEach(group => {
        if (group.length > 1) {
            duplicateRows.push(...group);
        } else {
            matchedRows.push(group[0]);
        }
    });

    matchedRows.sort((a, b) => a.queueIndex - b.queueIndex);

    return {
        rows,
        matchedRows,
        matchedCount: matchedRows.length,
        unmatchedRows,
        missingNameRows,
        duplicateRows,
        ambiguousRows
    };
}

function getLaunchMatrixQueueLookup(items) {
    const lookup = new Map();
    items.forEach((item, index) => {
        if (!item || item.status !== 'queued') return;
        [item.name, item.fullPath].forEach(value => {
            getLaunchMatrixAssetLookupKeys(value).forEach(key => {
                if (!lookup.has(key)) lookup.set(key, []);
                lookup.get(key).push({ item, index });
            });
        });
    });
    return lookup;
}

function getLaunchMatrixAssetLookupKeys(value) {
    const key = normalizeLaunchMatrixAssetKey(value);
    if (!key) return [];
    const extensionless = stripLaunchReviewExtension(key);
    return Array.from(new Set([key, extensionless].filter(Boolean)));
}

function normalizeLaunchMatrixAssetKey(value) {
    let text = String(value || '').trim();
    if (!text) return '';
    try {
        const parsed = new URL(text);
        text = parsed.pathname || text;
    } catch (error) {
        text = text.split(/[?#]/)[0];
    }
    const filename = text.replace(/\\/g, '/').split('/').filter(Boolean).pop() || text;
    try {
        return decodeURIComponent(filename).trim().toLowerCase();
    } catch (error) {
        return filename.trim().toLowerCase();
    }
}

function getLaunchMatrixAppliedQueueCount(items) {
    const safeItems = Array.isArray(items)
        ? items
        : (typeof uploadQueue !== 'undefined' ? uploadQueue : []);
    return safeItems.filter(item => item?.status === 'queued' && item.launchMatrixAdName).length;
}

function addLaunchMatrixDuplicateNameIssues(dataRows, detectedColumns, rowIssues, issues) {
    const adNameColumn = detectedColumns.ad_name;
    if (!adNameColumn) return;

    const groups = new Map();
    dataRows.forEach((row, index) => {
        const value = getLaunchMatrixCell(row, adNameColumn).trim().toLowerCase();
        if (!value) return;
        if (!groups.has(value)) groups.set(value, []);
        groups.get(value).push(index);
    });

    const duplicateGroups = Array.from(groups.values()).filter(indices => indices.length > 1);
    duplicateGroups.forEach(indices => {
        indices.forEach(index => rowIssues[index].push('Duplicate ad name'));
    });

    if (duplicateGroups.length) {
        const duplicateRows = duplicateGroups.reduce((total, indices) => total + indices.length, 0);
        issues.push({
            label: 'Duplicate ad names',
            detail: `${duplicateGroups.length} duplicate name${duplicateGroups.length === 1 ? '' : 's'} across ${duplicateRows} rows.`
        });
    }
}

function addLaunchMatrixUrlIssues(dataRows, detectedColumns, rowIssues, issues) {
    const urlColumns = [
        detectedColumns.creative_source ? { column: detectedColumns.creative_source, label: 'creative source URL' } : null,
        detectedColumns.destination_url ? { column: detectedColumns.destination_url, label: 'destination URL' } : null
    ].filter(Boolean);
    if (!urlColumns.length) return;

    const invalidByLabel = new Map();
    dataRows.forEach((row, index) => {
        urlColumns.forEach(({ column, label }) => {
            const value = getLaunchMatrixCell(row, column);
            if (!isLaunchMatrixUrlLike(value) || isLaunchMatrixValidUrl(value)) return;

            rowIssues[index].push(`Invalid ${label}`);
            invalidByLabel.set(label, (invalidByLabel.get(label) || 0) + 1);
        });
    });

    invalidByLabel.forEach((count, label) => {
        issues.push({
            label: `Invalid ${label}`,
            detail: `${count} URL-looking value${count === 1 ? '' : 's'} could not be parsed.`
        });
    });
}

function addLaunchMatrixCtaIssues(dataRows, detectedColumns, rowIssues, issues) {
    const ctaColumn = detectedColumns.cta;
    if (!ctaColumn) return;

    let unsupportedCount = 0;
    dataRows.forEach((row, index) => {
        const value = getLaunchMatrixCell(row, ctaColumn);
        if (!value) return;
        if (LAUNCH_MATRIX_CTA_VALUES.has(normalizeLaunchMatrixCta(value))) return;

        unsupportedCount += 1;
        rowIssues[index].push('Unsupported CTA');
    });

    if (unsupportedCount) {
        issues.push({
            label: 'Unsupported CTA values',
            detail: `${unsupportedCount} row${unsupportedCount === 1 ? ' uses' : 's use'} a CTA outside the supported list.`
        });
    }
}

function buildLaunchMatrixPreviewRow(row, detectedColumns, issues) {
    return {
        rowNumber: row.rowNumber,
        adName: getLaunchMatrixCell(row, detectedColumns.ad_name),
        creativeSource: getLaunchMatrixCell(row, detectedColumns.creative_source),
        primaryText: getLaunchMatrixCell(row, detectedColumns.primary_text),
        headline: getLaunchMatrixCell(row, detectedColumns.headline),
        issues: issues || []
    };
}

function getLaunchMatrixCell(row, column) {
    if (!column) return '';
    return String(row.cells[column.index] == null ? '' : row.cells[column.index]).trim();
}

function normalizeLaunchMatrixHeader(value) {
    return stripLaunchMatrixBom(value)
        .trim()
        .toLowerCase()
        .replace(/[\s\-]+/g, '_')
        .replace(/_+/g, '_');
}

function normalizeLaunchMatrixCta(value) {
    return String(value || '').trim().toUpperCase().replace(/[\s\-]+/g, '_');
}

function stripLaunchMatrixBom(value) {
    return String(value == null ? '' : value).replace(/^\uFEFF/, '');
}

function isLaunchMatrixUrlLike(value) {
    return /^(https?:\/\/|www\.|[a-z][a-z0-9+.-]*:\/\/)/i.test(String(value || '').trim());
}

function isLaunchMatrixValidUrl(value) {
    const text = String(value || '').trim();
    const withProtocol = /^www\./i.test(text) ? `https://${text}` : text;
    try {
        const parsed = new URL(withProtocol);
        return ['http:', 'https:'].includes(parsed.protocol) && Boolean(parsed.hostname);
    } catch (error) {
        return false;
    }
}

function renderLaunchValidation(model) {
    const rows = model.validationRows || [];

    return `
        <div class="mt-3 pt-3 border-t border-gray-200">
            <div class="flex items-center justify-between gap-2 mb-2">
                <p class="text-xs font-semibold text-gray-700">Launch Validation</p>
                <span class="text-[11px] text-gray-500">${launchValidationSummary(rows)}</span>
            </div>
            <div class="space-y-1">
                ${rows.map(renderLaunchValidationRow).join('')}
            </div>
        </div>
    `;
}

function launchValidationSummary(rows) {
    const blockers = rows.filter(row => row.status === 'blocker').length;
    const advisories = rows.filter(row => row.status === 'advisory').length;
    if (blockers > 0) return `${blockers} blocker${blockers === 1 ? '' : 's'}`;
    if (advisories > 0) return `${advisories} advisor${advisories === 1 ? 'y' : 'ies'}`;
    return 'Ready';
}

function renderLaunchValidationRow(row) {
    const classes = {
        blocker: {
            pill: 'bg-amber-100 text-amber-800',
            text: 'text-amber-800'
        },
        advisory: {
            pill: 'bg-blue-100 text-blue-700',
            text: 'text-blue-700'
        },
        ready: {
            pill: 'bg-green-100 text-green-700',
            text: 'text-green-700'
        }
    };
    const labels = {
        blocker: 'Blocker',
        advisory: 'Advisory',
        ready: 'Ready'
    };
    const cls = classes[row.status] || classes.ready;
    const title = row.title || [row.label, row.detail, row.impact].filter(Boolean).join(' - ');

    return `
        <div class="rounded-md border border-gray-200 bg-white px-2 py-2 text-xs" title="${escapeLaunchReviewHtml(title)}">
            <div class="hidden md:grid grid-cols-[4.8rem_minmax(0,0.8fr)_minmax(0,1.2fr)_5.5rem] gap-2 items-center">
                <span class="inline-flex justify-center px-2 py-0.5 rounded-full text-[11px] font-medium ${cls.pill}">${labels[row.status] || 'Ready'}</span>
                <p class="font-medium text-gray-800 truncate">${escapeLaunchReviewHtml(row.label)}</p>
                <p class="text-gray-500 break-words">${escapeLaunchReviewHtml(row.detail)}</p>
                <p class="font-medium ${cls.text} break-words">${escapeLaunchReviewHtml(row.impact)}</p>
            </div>
            <div class="md:hidden space-y-1">
                <div class="flex items-start justify-between gap-2">
                    <p class="font-medium text-gray-800 min-w-0 break-words">${escapeLaunchReviewHtml(row.label)}</p>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium ${cls.pill} flex-shrink-0">${labels[row.status] || 'Ready'}</span>
                </div>
                <p class="text-gray-500 break-words">${escapeLaunchReviewHtml(row.detail)}</p>
                <p class="font-medium ${cls.text} break-words">${escapeLaunchReviewHtml(row.impact)}</p>
            </div>
        </div>
    `;
}

function renderLaunchPlanRow(row, index) {
    const title = row.assetNames?.length ? row.assetNames.join('\n') : row.name;
    return `
        <div class="rounded-md border border-gray-200 bg-white px-2 py-2 text-xs" title="${escapeLaunchReviewHtml(title)}">
            <div class="hidden md:grid grid-cols-[minmax(0,1.35fr)_minmax(4rem,0.55fr)_minmax(5rem,0.75fr)_minmax(0,1.1fr)] gap-2 items-center">
                <div class="min-w-0">
                    <p class="font-medium text-gray-800 truncate">${escapeLaunchReviewHtml(row.name)}</p>
                    ${row.detail ? `<p class="text-[11px] text-gray-500 truncate">${escapeLaunchReviewHtml(row.detail)}</p>` : ''}
                </div>
                <p class="text-gray-600 truncate">${escapeLaunchReviewHtml(row.assetLabel)}</p>
                <p class="text-gray-700 truncate">${escapeLaunchReviewHtml(row.modeLabel)}</p>
                <p class="text-gray-500 truncate">${escapeLaunchReviewHtml(row.note || `Row ${index + 1}`)}</p>
            </div>
            <div class="md:hidden space-y-1">
                <div class="flex items-start justify-between gap-2">
                    <p class="font-medium text-gray-800 min-w-0 break-words">${escapeLaunchReviewHtml(row.name)}</p>
                    <span class="text-[11px] text-gray-500 flex-shrink-0">${escapeLaunchReviewHtml(row.assetLabel)}</span>
                </div>
                <p class="text-gray-700">${escapeLaunchReviewHtml(row.modeLabel)}</p>
                ${row.detail ? `<p class="text-[11px] text-gray-500 break-words">${escapeLaunchReviewHtml(row.detail)}</p>` : ''}
                ${row.note ? `<p class="text-gray-500 break-words">${escapeLaunchReviewHtml(row.note)}</p>` : ''}
            </div>
        </div>
    `;
}

function launchReadinessChip(label, ready) {
    return launchReviewChip(`${label}: ${ready ? 'Ready' : 'Missing'}`, ready ? 'green' : 'amber');
}

function launchReviewChip(label, tone) {
    const classes = {
        gray: 'bg-gray-100 text-gray-700',
        blue: 'bg-blue-100 text-blue-700',
        green: 'bg-green-100 text-green-700',
        amber: 'bg-amber-100 text-amber-800'
    };
    return `<span class="px-2 py-1 rounded-full text-xs font-medium ${classes[tone] || classes.gray}">${escapeLaunchReviewHtml(label)}</span>`;
}

function renderLaunchReviewAdvisory(advisory) {
    const classes = {
        gray: 'text-gray-500',
        blue: 'text-blue-700',
        amber: 'text-amber-700'
    };
    return `<p class="text-xs leading-snug ${classes[advisory.tone] || classes.gray}">${escapeLaunchReviewHtml(advisory.text)}</p>`;
}

function escapeLaunchReviewHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[char]));
}

if (typeof window !== 'undefined') {
    window.renderLaunchReview = renderLaunchReview;
    window.getLaunchReviewModel = getLaunchReviewModel;
    window.exportLaunchPlanCsv = exportLaunchPlanCsv;
    window.chooseLaunchMatrixCsv = chooseLaunchMatrixCsv;
    window.handleLaunchMatrixCsvFile = handleLaunchMatrixCsvFile;
    window.clearLaunchMatrixCsvPreview = clearLaunchMatrixCsvPreview;
    window.downloadLaunchMatrixTemplateCsv = downloadLaunchMatrixTemplateCsv;
    window.applyLaunchMatrixToQueue = applyLaunchMatrixToQueue;
    window.clearLaunchMatrixQueueNames = clearLaunchMatrixQueueNames;
    window.launchMatrixPreviewState = launchMatrixPreviewState;
}

if (typeof module !== 'undefined') {
    module.exports = {
        PLACEMENT_SUFFIX_PATTERN,
        LAUNCH_REVIEW_PLACEMENT_PATTERNS,
        LAUNCH_MATRIX_TEMPLATE_COLUMNS,
        LAUNCH_MATRIX_CTA_VALUES,
        getLaunchReviewPlanRows,
        getLaunchReviewPlacementPlan,
        parseLaunchReviewPlacement,
        getLaunchReviewAdsetReadiness,
        normalizeLaunchReviewStatus,
        parseLaunchReviewMetaDate,
        formatLaunchReviewUtc,
        getLaunchValidationRows,
        getLaunchReadinessSnapshotItems,
        getLaunchCsvPreviewSummary,
        getLaunchValidationCounts,
        getLaunchPlanCsvRows,
        launchPlanRowsToCsv,
        escapeLaunchPlanCsvCell,
        getLaunchNamingChecks,
        isGenericLaunchPlanName,
        getLaunchNamingTokens,
        parseLaunchMatrixCsv,
        detectLaunchMatrixColumns,
        buildLaunchMatrixPreview,
        getLaunchMatrixTemplateCsv,
        launchMatrixRowsToCsv,
        getLaunchMatrixIdSignals,
        getLaunchMatrixApplyRows,
        getLaunchMatrixQueueApplyPlan,
        getLaunchMatrixQueueLookup,
        getLaunchMatrixAssetLookupKeys,
        normalizeLaunchMatrixAssetKey,
        getLaunchMatrixAppliedQueueCount,
        getLaunchMatrixAppliedAdName,
        getLaunchMatrixPreviewState,
        normalizeLaunchMatrixHeader,
        normalizeLaunchMatrixCta,
        isLaunchMatrixUrlLike,
        isLaunchMatrixValidUrl,
        launchReviewAdvisories,
        escapeLaunchReviewHtml
    };
}
