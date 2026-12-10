// ============================================
// Shared Application State
// ============================================
// Central state module for the Atlas application.
// All modules access this via window.Atlas.state
//
// This file should be loaded FIRST before all other scripts.
// It provides a clean namespace for shared state.

window.Atlas = window.Atlas || {};

window.Atlas.state = {
    // Upload queue
    uploadQueue: [],
    activeQueueTab: 'queue', // 'queue' or 'results'

    // Google OAuth
    googleAccessToken: null,
    googleApiKey: null,
    googleClientId: null,
    pickerApiLoaded: false,

    // Meta data
    pages: [],
    ads: [],
    adsets: [],
    campaigns: [],

    // Selected items
    selectedAccount: null,
    // Currency of the selected ad account. Budgets are entered and spent in
    // this currency, never assumed to be USD.
    selectedAccountCurrency: null,
    selectedPage: null,
    selectedTemplate: null,
    selectedAdset: null,

    // Google Drive state
    isScanningDrive: false,
    recentFolders: [],
    currentFolderId: 'root',
    folderPath: [{ id: 'root', name: 'My Drive' }],
    currentFolderItems: [],

    // Search state
    searchTimeout: null,
    isSearchMode: false,
    savedSearchQuery: '',
    currentSearchFolderId: null,
    currentTypeFilter: 'all',
    currentSearchResults: [],

    // Selection state
    browserSelectedFiles: new Map(),
    browserSelectedFolders: new Map(),
    queueSelectedIndices: new Set(),

    // Upload history
    uploadHistory: [],

    // Pending operations
    pendingDriveFiles: [],
    selectedFileIds: new Set(),

    // Create form data
    adsetTemplateData: null,
};

// SearchableSelect instances (populated by app.js after initialization)
window.Atlas.selects = {
    accountSelect: null,
    pageSelect: null,
    templateSelect: null,
    adsetSelect: null,
    templateAdsetSelect: null,
    createAdsetCampaignSelect: null,
    templateCampaignSelect: null,
    campaignAdsetTemplateSelect: null,
};

// ============================================
// Convenience Aliases
// ============================================
// During migration, we also expose state properties as globals
// for backward compatibility. These can be removed once all
// code is updated to use Atlas.state.xxx

// Create getters/setters that proxy to Atlas.state
// This allows existing code like `uploadQueue.push(x)` to work
// while we migrate to `Atlas.state.uploadQueue.push(x)`

Object.defineProperty(window, 'uploadQueue', {
    get: () => window.Atlas.state.uploadQueue,
    set: (v) => { window.Atlas.state.uploadQueue = v; }
});

Object.defineProperty(window, 'pages', {
    get: () => window.Atlas.state.pages,
    set: (v) => { window.Atlas.state.pages = v; }
});

Object.defineProperty(window, 'ads', {
    get: () => window.Atlas.state.ads,
    set: (v) => { window.Atlas.state.ads = v; }
});

Object.defineProperty(window, 'adsets', {
    get: () => window.Atlas.state.adsets,
    set: (v) => { window.Atlas.state.adsets = v; }
});

Object.defineProperty(window, 'campaigns', {
    get: () => window.Atlas.state.campaigns,
    set: (v) => { window.Atlas.state.campaigns = v; }
});

Object.defineProperty(window, 'selectedAccount', {
    get: () => window.Atlas.state.selectedAccount,
    set: (v) => { window.Atlas.state.selectedAccount = v; }
});

Object.defineProperty(window, 'selectedAccountCurrency', {
    get: () => window.Atlas.state.selectedAccountCurrency,
    set: (v) => { window.Atlas.state.selectedAccountCurrency = v; }
});

Object.defineProperty(window, 'selectedPage', {
    get: () => window.Atlas.state.selectedPage,
    set: (v) => { window.Atlas.state.selectedPage = v; }
});

Object.defineProperty(window, 'selectedTemplate', {
    get: () => window.Atlas.state.selectedTemplate,
    set: (v) => { window.Atlas.state.selectedTemplate = v; }
});

Object.defineProperty(window, 'selectedAdset', {
    get: () => window.Atlas.state.selectedAdset,
    set: (v) => { window.Atlas.state.selectedAdset = v; }
});

Object.defineProperty(window, 'activeQueueTab', {
    get: () => window.Atlas.state.activeQueueTab,
    set: (v) => { window.Atlas.state.activeQueueTab = v; }
});

Object.defineProperty(window, 'uploadHistory', {
    get: () => window.Atlas.state.uploadHistory,
    set: (v) => { window.Atlas.state.uploadHistory = v; }
});

Object.defineProperty(window, 'recentFolders', {
    get: () => window.Atlas.state.recentFolders,
    set: (v) => { window.Atlas.state.recentFolders = v; }
});

Object.defineProperty(window, 'googleAccessToken', {
    get: () => window.Atlas.state.googleAccessToken,
    set: (v) => { window.Atlas.state.googleAccessToken = v; }
});

Object.defineProperty(window, 'googleApiKey', {
    get: () => window.Atlas.state.googleApiKey,
    set: (v) => { window.Atlas.state.googleApiKey = v; }
});

Object.defineProperty(window, 'googleClientId', {
    get: () => window.Atlas.state.googleClientId,
    set: (v) => { window.Atlas.state.googleClientId = v; }
});

Object.defineProperty(window, 'pickerApiLoaded', {
    get: () => window.Atlas.state.pickerApiLoaded,
    set: (v) => { window.Atlas.state.pickerApiLoaded = v; }
});

Object.defineProperty(window, 'isScanningDrive', {
    get: () => window.Atlas.state.isScanningDrive,
    set: (v) => { window.Atlas.state.isScanningDrive = v; }
});

Object.defineProperty(window, 'adsetTemplateData', {
    get: () => window.Atlas.state.adsetTemplateData,
    set: (v) => { window.Atlas.state.adsetTemplateData = v; }
});

// Google Drive specific state (also in google-drive.js, will be migrated)
Object.defineProperty(window, 'currentFolderId', {
    get: () => window.Atlas.state.currentFolderId,
    set: (v) => { window.Atlas.state.currentFolderId = v; }
});

Object.defineProperty(window, 'folderPath', {
    get: () => window.Atlas.state.folderPath,
    set: (v) => { window.Atlas.state.folderPath = v; }
});

Object.defineProperty(window, 'isSearchMode', {
    get: () => window.Atlas.state.isSearchMode,
    set: (v) => { window.Atlas.state.isSearchMode = v; }
});

Object.defineProperty(window, 'savedSearchQuery', {
    get: () => window.Atlas.state.savedSearchQuery,
    set: (v) => { window.Atlas.state.savedSearchQuery = v; }
});

Object.defineProperty(window, 'currentSearchFolderId', {
    get: () => window.Atlas.state.currentSearchFolderId,
    set: (v) => { window.Atlas.state.currentSearchFolderId = v; }
});

Object.defineProperty(window, 'queueSelectedIndices', {
    get: () => window.Atlas.state.queueSelectedIndices,
    set: (v) => { window.Atlas.state.queueSelectedIndices = v; }
});

console.log('[Atlas] State module initialized');
