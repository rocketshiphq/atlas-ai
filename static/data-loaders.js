// ============================================
// Data Loaders Module
// ============================================
// Handles loading data from Meta Ads API:
// - Accounts, Pages, Ads, Ad Sets, Campaigns
//
// Dependencies:
// - Atlas.state (pages, ads, adsets, campaigns, selectedAccount, etc.)
// - accountSelect, pageSelect, templateSelect, adsetSelect (from app.js)
// - showToast() from ui-components.js
// - handleTemplatePageSelection() from app.js

// Promise that resolves when pages are loaded (used to prevent race conditions)
// Clear values left by earlier versions even when a session is already active.
try { localStorage.removeItem('pageAccessToken'); } catch (_) {}
let pagesLoadedPromise = null;
let pagesLoadedResolve = null;

function initPagesLoadedPromise() {
    pagesLoadedPromise = new Promise(resolve => {
        pagesLoadedResolve = resolve;
    });
}

// Initialize on module load
initPagesLoadedPromise();

// ============================================
// Account Loading
// ============================================
async function loadAccounts() {
    accountSelect.close();
    accountSelect.setLoading(true);
    try {
        const response = await fetch('/api/meta/accounts');
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            const detail = err.detail || `Failed to load accounts (HTTP ${response.status})`;
            const msg = response.status === 429
                ? `Atlas hit Meta's rate limit. Retry in a few minutes. ${detail}`
                : detail;
            showToast(msg, response.status === 429 ? 'warning' : 'error');
            accountSelect.setOptions([]);
            accountSelect.setLoading(false);
            return;
        }
        const data = await response.json();

        const options = (data.accounts || []).map(acc => ({
            value: acc.id,
            label: acc.name,
            subtitle: acc.id,
            data: acc
        }));

        accountSelect.setOptions(options);

        // setValue() below does not fire onChange, so the currency has to be
        // restored explicitly or the budget field would fall back to a generic
        // label on a page reload.
        const currencyFor = (accountId) =>
            options.find(o => o.value === accountId)?.data?.currency || null;

        // Restore saved account from localStorage, but ONLY if server session doesn't
        // already have an account (checkAuthStatus sets selectedAccount before calling us
        // if the server session has account_id, and it also handles loadAdsAndAdsets)
        const savedAccountId = localStorage.getItem('accountId');
        if (!selectedAccount && savedAccountId && options.some(o => o.value === savedAccountId)) {
            accountSelect.setValue(savedAccountId);
            selectedAccount = savedAccountId;
            selectedAccountCurrency = currencyFor(savedAccountId);
            // The saved Page may no longer be accessible on this account.
            // Restore the account even if its old Page is rejected by the server.
            const savedPageId = localStorage.getItem('pageId');
            selectedPage = null;
            pageSelect.clear();
            try {
                let { response: saveRes, data: saveData } = await apiMutation(
                    '/api/meta/select-account', {
                        body: { account_id: savedAccountId, page_id: savedPageId || '' }
                    }
                );
                if (selectedAccount !== savedAccountId) return;
                if (savedPageId && saveRes.status === 400) {
                    localStorage.removeItem('pageId');
                    ({ response: saveRes, data: saveData } = await apiMutation(
                        '/api/meta/select-account', {
                            body: { account_id: savedAccountId, page_id: '' }
                        }
                    ));
                }
                if (selectedAccount !== savedAccountId) return;
                if (!saveRes.ok) {
                    console.error('Failed to save account to session:', saveData);
                    accountSelect.clear();
                    selectedAccount = null;
                    selectedAccountCurrency = null;
                    return;
                }
                // Startup's parallel loadPages(null) has already resolved the
                // old gate. Reload pages for the restored account before ads.
                initPagesLoadedPromise();
                await loadPages(savedAccountId);
                if (selectedAccount !== savedAccountId) return;
                if (!selectedPage && savedPageId && localStorage.getItem('pageId') === savedPageId
                    && pages.some(page => page.id === savedPageId)) {
                    selectedPage = { id: savedPageId };
                }
                await loadAdsAndAdsets();
            } catch (e) {
                console.error('Error restoring account selection:', e);
            }
        } else if (selectedAccount && savedAccountId) {
            // Server already has account - just update the dropdown UI
            accountSelect.setValue(selectedAccount);
            selectedAccountCurrency = currencyFor(selectedAccount);
        }
    } catch (error) {
        console.error('Error loading accounts:', error);
    } finally {
        accountSelect.setLoading(false);
    }
}

// ============================================
// Page Loading
// ============================================
async function loadPages(accountId) {
    const resolvePages = pagesLoadedResolve;
    // Pages are scoped to the SELECTED ad account so the backend makes one
    // promote_pages call instead of fanning out across every account. Without
    // an account, the dropdown stays empty until the user picks one — but the
    // pagesLoadedPromise gate is still resolved so handleTemplatePageSelection
    // doesn't hang waiting forever.
    if (!accountId) {
        pages = [];
        pageSelect.setOptions([]);
        if (resolvePages) resolvePages();
        return;
    }

    pageSelect.setLoading(true);
    try {
        const response = await fetch(`/api/meta/pages?account_id=${encodeURIComponent(accountId)}`);
        if (selectedAccount !== accountId) return;
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            if (selectedAccount !== accountId) return;
            const detail = err.detail || `Failed to load pages (HTTP ${response.status})`;
            const msg = response.status === 429
                ? `Atlas hit Meta's rate limit. Retry in a few minutes. ${detail}`
                : detail;
            showToast(msg, response.status === 429 ? 'warning' : 'error');
            pages = [];
            pageSelect.setOptions([]);
        } else {
            const data = await response.json();
            if (selectedAccount !== accountId) return;
            const loadedPages = data.pages || [];

            // If we have a saved page ID not in this account's promote_pages,
            // try to resolve it via Add-by-ID (scoped to current account).
            const savedPageId = localStorage.getItem('pageId');
            if (savedPageId && !loadedPages.some(p => p.id === savedPageId)) {
                try {
                    const pageResponse = await fetch(
                        `/api/meta/page/${encodeURIComponent(savedPageId)}?account_id=${encodeURIComponent(accountId)}`
                    );
                    if (pageResponse.ok) {
                        const pageData = await pageResponse.json();
                        if (pageData.page) {
                            loadedPages.push(pageData.page);
                        }
                    }
                } catch (e) {
                    console.error('Could not restore saved page:', e);
                }
            }

            if (selectedAccount !== accountId) return;
            pages = loadedPages;
            const options = pages.map(page => ({
                value: page.id,
                label: page.name,
                subtitle: page.id,
                data: page
            }));

            pageSelect.setOptions(options);

            // Page auto-select rules, in priority order:
            // 1. Saved page from localStorage if it's in this account's list:
            //    set the dropdown value but don't fire onChange (state is
            //    already consistent from prior /select-account); template
            //    auto-detect still confirms via actor_id.
            // 2. Otherwise, if the account has exactly ONE connected page,
            //    auto-select it. Single-page accounts (most clients) have
            //    no ambiguity, and this saves a redundant manual click.
            //    .select() fires onChange so selectedPage / localStorage /
            //    session all update consistently. Template actor_id check
            //    still runs later and either confirms or clears via
            //    showPageFallback.
            if (savedPageId && options.some(o => o.value === savedPageId)) {
                pageSelect.setValue(savedPageId);
            } else if (options.length === 1) {
                pageSelect.select(options[0].value);
            } else if (options.length === 0 && typeof showPageFallback === 'function') {
                // Zero pages is a successful response, so the dropdown would
                // otherwise just read "No items available" and leave the user
                // guessing. It nearly always means no Page-level role on this
                // account — say so here rather than waiting for the user to
                // pick a template and hit the actor_id lookup failure.
                showPageFallback(
                    'You don\'t have access to any Facebook Page on this ad account. ' +
                    'Your login is fine — Meta returned zero pages you can advertise under. ' +
                    'Ask a Meta Business Manager admin to open Business Settings → Accounts → ' +
                    'Pages → [the Page] → Assign People and add your user with the \'Advertise\' task.'
                );
            }
        }
    } catch (error) {
        if (selectedAccount !== accountId) return;
        console.error('Error loading pages:', error);
        showToast('Failed to load pages. Check your connection and retry.', 'error');
    } finally {
        if (selectedAccount === accountId) pageSelect.setLoading(false);
        if (resolvePages) resolvePages();
    }
}

// ============================================
// Campaign Loading
// ============================================
async function loadCampaigns() {
    try {
        const response = await fetch('/api/meta/campaigns');
        const data = await response.json();

        if (!response.ok) {
            console.error('Error loading campaigns:', data);
            showToast(`Failed to load campaigns: ${data.detail || 'Unknown error'}`, 'error');
            return [];
        }

        campaigns = data.campaigns || [];
        return campaigns;
    } catch (error) {
        console.error('Error loading campaigns:', error);
        showToast('Failed to load campaigns. Please try again.', 'error');
        return [];
    }
}

// ============================================
// Helper Functions
// ============================================

// Convert ads array to select options
function adsToOptions(adsList) {
    return adsList.map(ad => ({
        value: ad.id,
        label: ad.name || `Ad ${ad.id}`,
        status: ad.status,
        subtitle: ad.creative?.title || ad.id,
        data: ad
    }));
}

// Convert adsets array to select options
function adsetsToOptions(adsetsList) {
    return adsetsList.map(adset => {
        const campaign = adset.campaign || {};
        const budget = adset.daily_budget
            ? `$${(adset.daily_budget / 100).toFixed(0)}/day`
            : adset.lifetime_budget
                ? `$${(adset.lifetime_budget / 100).toFixed(0)} lifetime`
                : '';
        const objective = campaign.objective ? campaign.objective.replace(/_/g, ' ').toLowerCase() : '';

        // Build subtitle with campaign name prominently displayed
        const campaignLabel = campaign.name ? `Campaign: ${campaign.name}` : '';
        const details = [objective, budget].filter(Boolean).join(' • ');

        return {
            value: adset.id,
            label: adset.name || `Ad Set ${adset.id}`,
            status: adset.status,
            subtitle: campaignLabel + (details ? ` • ${details}` : ''),
            data: adset
        };
    });
}

// ============================================
// Ads and Ad Sets Loading
// ============================================
async function loadAdsAndAdsets() {
    templateSelect.setLoading(true);
    adsetSelect.setLoading(true);

    try {
        // Phase 1: Quick load - get first 100 items for immediate display
        const [quickAdsRes, quickAdsetsRes] = await Promise.all([
            fetch('/api/meta/ads?limit=100'),
            fetch('/api/meta/adsets?limit=100')
        ]);

        const quickAdsData = await quickAdsRes.json();
        const quickAdsetsData = await quickAdsetsRes.json();

        // Check for errors and log them
        if (!quickAdsRes.ok) {
            console.error('Error loading ads:', quickAdsData);
            showToast(`Failed to load ads: ${quickAdsData.detail || 'Unknown error'}`, 'error');
        }
        if (!quickAdsetsRes.ok) {
            console.error('Error loading ad sets:', quickAdsetsData);
            showToast(`Failed to load ad sets: ${quickAdsetsData.detail || 'Unknown error'}`, 'error');
        }

        ads = quickAdsData.ads || [];
        adsets = quickAdsetsData.adsets || [];

        console.log(`Loaded ${ads.length} ads and ${adsets.length} adsets`);

        // Display initial results immediately
        templateSelect.setOptions(adsToOptions(ads));
        adsetSelect.setOptions(adsetsToOptions(adsets));

        // Restore saved selections
        const savedTemplate = localStorage.getItem('templateAdId');
        if (savedTemplate && ads.some(a => a.id === savedTemplate)) {
            const templateData = ads.find(a => a.id === savedTemplate);
            templateSelect.setValue(savedTemplate);
            selectedTemplate = savedTemplate;

            // Trigger page selection from template (setValue doesn't trigger onChange)
            if (templateData) {
                await handleTemplatePageSelection(templateData);
            }
        }

        const savedAdset = localStorage.getItem('adSetId');
        if (savedAdset && adsets.some(a => a.id === savedAdset)) {
            adsetSelect.setValue(savedAdset);
            selectedAdset = savedAdset;
        }

        // Multi-page accounts get no auto-select from loadPages (single-page
        // accounts already do). Use the most recent ad's actor_id as a sensible
        // default so the user doesn't have to pick a page just to see the
        // dropdown working. Wait for pages to finish loading first since
        // loadPages and loadAdsAndAdsets run in parallel and either can win.
        // Skip if a page is already selected (saved page or template-driven).
        if (typeof pagesLoadedPromise !== 'undefined' && pagesLoadedPromise) {
            await pagesLoadedPromise;
        }
        if (!selectedPage?.id && pages.length > 1 && ads.length > 0) {
            const recentActorId = ads[0]?.creative?.actor_id;
            if (recentActorId && pages.some(p => p.id === recentActorId)) {
                pageSelect.select(recentActorId);
            }
        }

        // Check if there's more data to load
        const hasMoreAds = quickAdsData.has_more;
        const hasMoreAdsets = quickAdsetsData.has_more;

        // Turn off main loading - dropdown is now usable with initial items
        templateSelect.setLoading(false);
        adsetSelect.setLoading(false);

        if (hasMoreAds || hasMoreAdsets) {
            // Phase 2: Background load - fetch all remaining data
            // Show background loading indicator (doesn't disable dropdown)
            if (hasMoreAds) {
                templateSelect.setBackgroundLoading(true, `Loading all (${ads.length}+ ads)...`);
            }
            if (hasMoreAdsets) {
                adsetSelect.setBackgroundLoading(true, `Loading all (${adsets.length}+ ad sets)...`);
            }

            const [fullAdsRes, fullAdsetsRes] = await Promise.all([
                hasMoreAds ? fetch('/api/meta/ads') : Promise.resolve(null),
                hasMoreAdsets ? fetch('/api/meta/adsets') : Promise.resolve(null)
            ]);

            if (fullAdsRes) {
                const fullAdsData = await fullAdsRes.json();
                templateSelect.setBackgroundLoading(false);
                if (!fullAdsRes.ok) {
                    // Phase 2 failure (often 429 rate limit). Keep the
                    // Phase 1 quick-load ads visible instead of wiping the
                    // dropdown to empty. Surface a toast so the user knows.
                    console.error('Error loading full ads:', fullAdsData);
                    if (fullAdsRes.status === 429) {
                        showToast('Meta rate limit hit while loading all ads. Showing first 100 only. Try again in a few minutes.', 'warning');
                    } else {
                        showToast(`Failed to load all ads: ${fullAdsData.detail || 'Unknown error'}`, 'error');
                    }
                } else {
                    ads = fullAdsData.ads || [];
                    templateSelect.setOptions(adsToOptions(ads));

                    // Restore only when the quick load did not establish a selection.
                    if (!templateSelect.getValue() && savedTemplate && ads.some(a => a.id === savedTemplate)) {
                        const templateData = ads.find(a => a.id === savedTemplate);
                        templateSelect.setValue(savedTemplate);
                        selectedTemplate = savedTemplate;

                        // Trigger page selection if not already set
                        if (templateData && !selectedPage?.id) {
                            await handleTemplatePageSelection(templateData);
                        }
                    }
                }
            }

            if (fullAdsetsRes) {
                const fullAdsetsData = await fullAdsetsRes.json();
                adsetSelect.setBackgroundLoading(false);
                if (!fullAdsetsRes.ok) {
                    console.error('Error loading full ad sets:', fullAdsetsData);
                    if (fullAdsetsRes.status === 429) {
                        showToast('Meta rate limit hit while loading all ad sets. Showing first 100 only. Try again in a few minutes.', 'warning');
                    } else {
                        showToast(`Failed to load all ad sets: ${fullAdsetsData.detail || 'Unknown error'}`, 'error');
                    }
                } else {
                    adsets = fullAdsetsData.adsets || [];
                    adsetSelect.setOptions(adsetsToOptions(adsets));

                    // Refresh the selected ad set's metadata for Launch Review.
                    adsetSelect.setValue(adsetSelect.getValue() || savedAdset);
                    selectedAdset = adsetSelect.getValue();
                    if (typeof renderLaunchReview === 'function') {
                        renderLaunchReview();
                    }
                }
            }
        }

    } catch (error) {
        console.error('Error loading ads/adsets:', error);
        templateSelect.setLoading(false);
        adsetSelect.setLoading(false);
        templateSelect.setBackgroundLoading(false);
        adsetSelect.setBackgroundLoading(false);
    }
}
