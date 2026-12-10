// ============ Google Drive Integration ============

// HTML-escape any Drive-sourced or server-sourced string before it is placed
// into innerHTML. Drive file/folder names are attacker-controllable (a shared
// file named `<img src=x onerror=...>` would otherwise execute in the victim's
// authenticated session). File-local + uniquely named so it never depends on
// another script's load order.
function driveEscapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]));
}

// Escape a value that is interpolated into a JS single-quoted string that itself
// lives inside a double-quoted HTML attribute (inline onclick handlers below).
// The browser HTML-decodes the attribute first, THEN runs the JS, so we JS-escape
// (backslash, quote) first and HTML-encode the result. The old code escaped only
// single quotes, so a Drive filename containing `"` or `>` broke out of the
// attribute and executed script.
function driveEscapeAttrJs(value) {
    return String(value ?? '')
        .replace(/\\/g, '\\\\')
        .replace(/'/g, "\\'")
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

async function checkGoogleAuthStatus() {
    try {
        const response = await fetch('/api/google/status');
        const data = await response.json();

        const notConnected = document.getElementById('drive-not-connected');
        const expired = document.getElementById('drive-expired');
        const connected = document.getElementById('drive-connected');

        // Store public Google app configuration for the Drive browser.
        googleClientId = data.client_id;
        googleApiKey = data.api_key;

        // Hide all states first
        notConnected?.classList.add('hidden');
        expired?.classList.add('hidden');
        connected?.classList.add('hidden');

        if (data.authenticated) {
            connected?.classList.remove('hidden');
            loadPickerApi();

            // Auto-open file picker if just authenticated via OAuth
            const urlParams = new URLSearchParams(window.location.search);
            if (urlParams.get('google_authenticated') === 'true') {
                // Clean up URL
                window.history.replaceState({}, '', window.location.pathname);
                // Auto-open the folder browser after a short delay
                setTimeout(() => openFolderBrowser(), 500);
            }
        } else if (data.expired) {
            expired?.classList.remove('hidden');
        } else {
            notConnected?.classList.remove('hidden');
        }
    } catch (error) {
        console.error('Error checking Google auth status:', error);
    }
}

// Load Google Picker API
function loadPickerApi() {
    if (typeof gapi !== 'undefined' && !pickerApiLoaded) {
        gapi.load('picker', () => {
            pickerApiLoaded = true;
            console.log('Google Picker API loaded');
        });
    }
}

// Disconnect Google Drive
document.getElementById('disconnect-drive')?.addEventListener('click', async () => {
    await mutationFetch('/api/google/logout');
    googleAccessToken = null;
    checkGoogleAuthStatus();
});

// Open custom folder browser
document.getElementById('open-picker-btn')?.addEventListener('click', () => {
    if (isScanningDrive) return; // Prevent opening while scanning
    openFolderBrowser();
});

// Helper to set Drive button state
function setDriveButtonEnabled(enabled) {
    const btn = document.getElementById('open-picker-btn');
    if (!btn) return;

    if (enabled) {
        btn.disabled = false;
        btn.classList.remove('opacity-50', 'cursor-not-allowed');
        btn.innerHTML = `
            <svg class="w-5 h-5 mr-2" viewBox="0 0 24 24" fill="currentColor">
                <path d="M7.71 3.5L1.15 15l3.43 6 6.56-11.5-3.43-6zm9.58 0l-6.56 11.5 3.43 6 6.56-11.5-3.43-6zm-5.72 10l-3.43 6h13.72l3.43-6H11.57z"/>
            </svg>
            Select from Google Drive
        `;
    } else {
        btn.disabled = true;
        btn.classList.add('opacity-50', 'cursor-not-allowed');
        btn.innerHTML = `
            <svg class="animate-spin h-5 w-5 mr-2" fill="none" viewBox="0 0 24 24">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            Processing...
        `;
    }
}

// Custom folder browser state is now managed in state.js
// Variables accessed via window globals that proxy to Atlas.state:
// currentFolderId, folderPath, isSearchMode, savedSearchQuery, currentSearchFolderId, queueSelectedIndices

// Local state that doesn't need to be shared
let currentFolderItems = []; // Store current folder items for filtering
let searchTimeout = null; // For debouncing search
let currentTypeFilter = 'all'; // Track type filter: 'all', 'folder', 'video', 'image'
let browserSelectedFiles = new Map(); // Track selected files in browser: id -> file object
let browserSelectedFolders = new Map(); // Track selected folders in browser: id -> {id, name}

// Open custom folder browser modal
async function openFolderBrowser() {
    const modal = document.getElementById('folder-browser-modal');
    modal.classList.remove('hidden');
    currentFolderId = 'root';
    folderPath = [{ id: 'root', name: 'My Drive' }];
    isSearchMode = false;
    currentSearchFolderId = null;
    savedSearchQuery = '';
    // Clear search input and hide pills
    const searchInput = document.getElementById('folder-search');
    if (searchInput) searchInput.value = '';
    const scopePill = document.getElementById('search-scope-pill');
    if (scopePill) scopePill.classList.add('hidden');
    // Reset type filter to 'all'
    currentTypeFilter = 'all';
    const typePill = document.getElementById('type-filter-pill');
    if (typePill) typePill.classList.add('hidden');
    const filterLabel = document.getElementById('type-filter-label');
    if (filterLabel) filterLabel.textContent = 'Type';
    const filterIcon = document.getElementById('type-filter-icon');
    if (filterIcon) {
        filterIcon.innerHTML = '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h7"/></svg>';
        filterIcon.className = 'w-5 h-5 text-gray-500';
    }
    const activeFilters = document.getElementById('active-filters');
    if (activeFilters) activeFilters.classList.add('hidden');
    // Keep browserSelectedFiles across sessions to allow multi-folder selection
    updateBrowserSelectedCount();
    // Load and render recent folders
    loadRecentFolders();
    renderRecentFolders();
    await loadFolderContents('root');
}

// Close folder browser
function closeFolderBrowser() {
    document.getElementById('folder-browser-modal').classList.add('hidden');
    // DON'T clear search or selected files - persist them for multi-folder selection
    isSearchMode = false;
    // Close type filter dropdown if open
    document.getElementById('type-filter-dropdown')?.classList.add('hidden');
}

// Type filter dropdown functions
function toggleTypeFilterDropdown() {
    const dropdown = document.getElementById('type-filter-dropdown');
    dropdown.classList.toggle('hidden');
}

function setTypeFilter(type) {
    currentTypeFilter = type;
    const dropdown = document.getElementById('type-filter-dropdown');
    const filterBtn = document.getElementById('type-filter-btn');
    const filterLabel = document.getElementById('type-filter-label');
    const filterIcon = document.getElementById('type-filter-icon');
    const typePill = document.getElementById('type-filter-pill');
    const typePillIcon = document.getElementById('type-filter-pill-icon');
    const typePillLabel = document.getElementById('type-filter-pill-label');
    const activeFilters = document.getElementById('active-filters');

    // Close dropdown
    dropdown.classList.add('hidden');

    // Update button appearance and pill
    const typeConfig = {
        all: { label: 'Type', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h7"/></svg>', color: 'text-gray-500' },
        folder: { label: 'Folders', icon: '<svg fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z"/></svg>', color: 'text-yellow-500' },
        video: { label: 'Videos', icon: '<svg fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h6a2 2 0 012 2v8a2 2 0 01-2 2H4a2 2 0 01-2-2V6zm12.553 1.106A1 1 0 0014 8v4a1 1 0 00.553.894l2 1A1 1 0 0018 13V7a1 1 0 00-1.447-.894l-2 1z"/></svg>', color: 'text-purple-500' },
        image: { label: 'Images', icon: '<svg fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M4 3a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V5a2 2 0 00-2-2H4zm12 12H4l4-8 3 6 2-4 3 6z" clip-rule="evenodd"/></svg>', color: 'text-green-500' }
    };

    const config = typeConfig[type];
    filterLabel.textContent = config.label;
    filterIcon.innerHTML = config.icon;
    filterIcon.className = `w-5 h-5 ${config.color}`;

    // Show/hide type pill
    if (type !== 'all') {
        typePillIcon.innerHTML = config.icon;
        typePillIcon.className = `w-4 h-4 mr-1.5 ${config.color}`;
        typePillLabel.textContent = config.label;
        typePill.classList.remove('hidden');
    } else {
        typePill.classList.add('hidden');
    }

    // Update active filters visibility
    updateActiveFiltersVisibility();

    // Re-run search or filter with new type
    if (isSearchMode && savedSearchQuery) {
        performGlobalSearch(savedSearchQuery, currentSearchFolderId);
    } else if (currentFolderItems.length > 0) {
        // Filter current folder items by type
        filterFolderItemsByType();
    }
}

function filterFolderItemsByType() {
    if (currentTypeFilter === 'all') {
        renderFolderItems(currentFolderItems);
        return;
    }

    const filtered = currentFolderItems.filter(item => {
        if (currentTypeFilter === 'folder') return item.isFolder;
        if (currentTypeFilter === 'video') return !item.isFolder && item.type === 'video';
        if (currentTypeFilter === 'image') return !item.isFolder && item.type === 'image';
        return true;
    });

    renderFolderItems(filtered);
}

function updateActiveFiltersVisibility() {
    const activeFilters = document.getElementById('active-filters');
    const scopePill = document.getElementById('search-scope-pill');
    const typePill = document.getElementById('type-filter-pill');

    const hasScopePill = scopePill && !scopePill.classList.contains('hidden');
    const hasTypePill = typePill && !typePill.classList.contains('hidden');

    if (hasScopePill || hasTypePill) {
        activeFilters.classList.remove('hidden');
    } else {
        activeFilters.classList.add('hidden');
    }
}

// Close dropdown when clicking outside
document.addEventListener('click', function(e) {
    const dropdown = document.getElementById('type-filter-dropdown');
    const filterBtn = document.getElementById('type-filter-btn');
    if (dropdown && filterBtn && !filterBtn.contains(e.target) && !dropdown.contains(e.target)) {
        dropdown.classList.add('hidden');
    }
});

// Clear search input and reset to folder view
function clearSearch() {
    const searchInput = document.getElementById('folder-search');
    const clearBtn = document.getElementById('clear-search-btn');
    const resultCount = document.getElementById('search-result-count');
    const scopePill = document.getElementById('search-scope-pill');

    searchInput.value = '';
    savedSearchQuery = '';
    currentSearchFolderId = null;
    clearBtn.classList.add('hidden');
    resultCount.classList.add('hidden');
    if (scopePill) scopePill.classList.add('hidden');
    isSearchMode = false;

    // Show current folder contents
    renderFolderItems(currentFolderItems);
    updateBreadcrumb();
}

// Update clear button visibility based on search input
function updateClearButtonVisibility() {
    const searchInput = document.getElementById('folder-search');
    const clearBtn = document.getElementById('clear-search-btn');
    if (searchInput.value.trim().length > 0) {
        clearBtn.classList.remove('hidden');
    } else {
        clearBtn.classList.add('hidden');
    }
}

// Clear browser selection (called after adding to queue)
function clearBrowserSelection() {
    browserSelectedFiles.clear();
    browserSelectedFolders.clear();
    savedSearchQuery = '';
    updateBrowserSelectedCount();
}

// Search input handler with debouncing and global search
document.getElementById('folder-search')?.addEventListener('input', (e) => {
    const searchTerm = e.target.value.trim();

    // Save search query for persistence
    savedSearchQuery = searchTerm;

    // Update clear button visibility
    updateClearButtonVisibility();

    // Clear previous timeout
    if (searchTimeout) clearTimeout(searchTimeout);

    if (searchTerm.length === 0) {
        // Empty search - show current folder contents
        isSearchMode = false;
        document.getElementById('search-result-count').classList.add('hidden');
        renderFolderItems(currentFolderItems);
        updateBreadcrumb();
        return;
    }

    if (searchTerm.length < 2) {
        // Too short - just filter locally for now
        filterFolderItems(searchTerm.toLowerCase());
        return;
    }

    // Debounce the search (300ms)
    searchTimeout = setTimeout(() => {
        // Always search within current folder
        performGlobalSearch(searchTerm, currentFolderId);
    }, 300);
});

// Perform search (global or within a folder)
async function performGlobalSearch(query, folderId = null) {
    const listContainer = document.getElementById('folder-list');
    const pathContainer = document.getElementById('folder-path');
    const resultCountEl = document.getElementById('search-result-count');
    const scopePill = document.getElementById('search-scope-pill');
    const scopeFolderName = document.getElementById('search-scope-folder-name');

    // Track current search state
    isSearchMode = true;
    currentSearchFolderId = folderId;
    savedSearchQuery = query;

    const isSearchingInFolder = folderId && folderId !== 'root';
    const currentFolderName = folderPath[folderPath.length - 1]?.name || 'My Drive';

    // Show/hide search scope pill
    if (scopePill && scopeFolderName) {
        if (isSearchingInFolder) {
            scopeFolderName.textContent = currentFolderName;
            scopePill.classList.remove('hidden');
        } else {
            scopePill.classList.add('hidden');
        }
    }
    updateActiveFiltersVisibility();

    // Show searching indicator
    const scopeLabel = isSearchingInFolder ? `"${driveEscapeHtml(currentFolderName)}"` : 'all of Drive';
    const typeLabel = currentTypeFilter !== 'all' ? ` (${currentTypeFilter}s)` : '';
    pathContainer.innerHTML = `<span class="text-blue-600">Searching ${scopeLabel}${typeLabel}...</span>`;
    resultCountEl.classList.add('hidden');
    listContainer.innerHTML = '<div class="text-center py-8"><div class="animate-spin h-8 w-8 border-4 border-blue-500 border-t-transparent rounded-full mx-auto"></div><p class="mt-2 text-gray-500">Searching...</p></div>';

    try {
        let url = `/api/google/search?q=${encodeURIComponent(query)}`;
        if (isSearchingInFolder) {
            url += `&folder_id=${encodeURIComponent(folderId)}`;
        }
        if (currentTypeFilter !== 'all') {
            url += `&type=${encodeURIComponent(currentTypeFilter)}`;
        }
        const response = await fetch(url);
        const data = await response.json();

        if (data.error) {
            listContainer.innerHTML = `<div class="text-center py-8 text-red-500">${driveEscapeHtml(data.error)}</div>`;
            resultCountEl.classList.add('hidden');
            return;
        }

        const items = data.items || [];

        // Update breadcrumb to show search results
        pathContainer.innerHTML = `<span class="text-blue-600">Results for "${driveEscapeHtml(query)}"</span>`;

        // Show result count badge
        resultCountEl.textContent = `${items.length} found`;
        resultCountEl.classList.remove('hidden');

        if (items.length === 0) {
            const noResultsMsg = isSearchingInFolder
                ? `No results found. Try removing the folder filter above to search all of Drive.`
                : 'No folders or files found matching your search';
            listContainer.innerHTML = `<div class="text-center py-8 text-gray-500">${noResultsMsg}</div>`;
            return;
        }

        // Store and render search results
        currentSearchResults = items;
        renderSearchResults(items);

    } catch (error) {
        console.error('Search error:', error);
        listContainer.innerHTML = '<div class="text-center py-8 text-red-500">Error searching Google Drive</div>';
        resultCountEl.classList.add('hidden');
    }
}

// Remove search scope filter (pill X button) - search all of Drive instead
function removeSearchScopeFilter() {
    if (savedSearchQuery) {
        performGlobalSearch(savedSearchQuery, null);
    }
}

// Render search results (similar to folder items but with visual distinction)
function renderSearchResults(items) {
    const listContainer = document.getElementById('folder-list');

    listContainer.innerHTML = items.map(item => {
        if (item.isFolder) {
            const isFolderSelected = browserSelectedFolders.has(item.id);
            return `
                <div class="flex items-center p-3 hover:bg-yellow-50 rounded-lg border-b border-gray-100 ${isFolderSelected ? 'bg-yellow-50 border-yellow-200' : ''}">
                    <div class="mr-3 flex-shrink-0">
                        <input type="checkbox" class="w-5 h-5 rounded border-gray-300 text-yellow-600 focus:ring-yellow-500"
                               ${isFolderSelected ? 'checked' : ''}
                               onclick="event.stopPropagation(); toggleBrowserFolderSelection('${item.id}', '${driveEscapeAttrJs(item.name)}'); renderSearchResults(currentSearchResults);">
                    </div>
                    <div class="flex-1 flex items-center cursor-pointer" onclick="navigateToSearchResult('${item.id}', '${driveEscapeAttrJs(item.name)}')">
                        <div class="mr-3 flex-shrink-0">
                            <svg class="w-8 h-8 text-yellow-500" fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z"/></svg>
                        </div>
                        <div class="flex-1 min-w-0">
                            <p class="font-medium text-gray-800 truncate">${driveEscapeHtml(item.name)}</p>
                            <p class="text-xs text-gray-500">
                                Folder ${isFolderSelected ? '• <span class="text-yellow-600 font-medium">Selected</span>' : ''}
                                ${item.path && item.path !== 'Unknown' ? `<span class="text-gray-400 mx-1">•</span><span class="text-blue-500">in ${driveEscapeHtml(item.path)}</span>` : ''}
                            </p>
                        </div>
                        <svg class="w-5 h-5 text-gray-400 flex-shrink-0 ml-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/></svg>
                    </div>
                </div>
            `;
        } else {
            const isSelected = browserSelectedFiles.has(item.id);
            const fullPath = item.path ? `${item.path}/${item.name}` : item.name;
            return `
                <div class="flex items-center p-3 hover:bg-blue-50 rounded-lg cursor-pointer border-b border-gray-100 ${isSelected ? 'bg-blue-50 border-blue-200' : ''}"
                     onclick="toggleBrowserFileSelection('${driveEscapeAttrJs(item.id)}', '${driveEscapeAttrJs(item.name)}', '${driveEscapeAttrJs(item.type)}', '${driveEscapeAttrJs(fullPath)}', '${driveEscapeAttrJs(item.mimeType)}', ${item.size || 0}, '${driveEscapeAttrJs(item.thumbnailLink)}'); renderSearchResults(currentSearchResults);">
                    <div class="mr-3 flex-shrink-0">
                        <input type="checkbox" class="w-5 h-5 rounded border-gray-300 text-blue-600" ${isSelected ? 'checked' : ''}>
                    </div>
                    <div class="mr-3 flex-shrink-0">
                        ${item.type === 'video'
                            ? '<svg class="w-8 h-8 text-purple-500" fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h6a2 2 0 012 2v8a2 2 0 01-2 2H4a2 2 0 01-2-2V6zm12.553 1.106A1 1 0 0014 8v4a1 1 0 00.553.894l2 1A1 1 0 0018 13V7a1 1 0 00-1.447-.894l-2 1z"/></svg>'
                            : '<svg class="w-8 h-8 text-green-500" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M4 3a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V5a2 2 0 00-2-2H4zm12 12H4l4-8 3 6 2-4 3 6z" clip-rule="evenodd"/></svg>'
                        }
                    </div>
                    <div class="flex-1 min-w-0">
                        <p class="font-medium text-gray-800 truncate">${driveEscapeHtml(item.name)}</p>
                        <p class="text-xs text-gray-500">
                            ${item.type} • ${formatFileSize(item.size)}
                            ${item.path && item.path !== 'Unknown' ? `<span class="text-gray-400 mx-1">•</span><span class="text-blue-500">in ${driveEscapeHtml(item.path)}</span>` : ''}
                        </p>
                    </div>
                    ${isSelected ? '<svg class="w-5 h-5 text-blue-600 flex-shrink-0" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clip-rule="evenodd"/></svg>' : ''}
                </div>
            `;
        }
    }).join('');

    updateBrowserSelectedCount();
}

// Store search results for re-rendering
let currentSearchResults = [];

// Navigate to a folder from search results
async function navigateToSearchResult(folderId, folderName) {
    // Reset search mode and clear saved search query
    isSearchMode = false;
    savedSearchQuery = '';
    currentSearchFolderId = null;
    const searchInput = document.getElementById('folder-search');
    if (searchInput) searchInput.value = '';
    const scopePill = document.getElementById('search-scope-pill');
    if (scopePill) scopePill.classList.add('hidden');

    // Show loading in breadcrumb while fetching path
    const pathContainer = document.getElementById('folder-path');
    pathContainer.innerHTML = '<span class="text-gray-400">Loading path...</span>';

    // Fetch the full folder path
    try {
        const response = await fetch(`/api/google/folder/${folderId}/path`);
        const data = await response.json();

        if (data.path && data.path.length > 0) {
            folderPath = data.path;
        } else {
            folderPath = [{ id: 'root', name: 'My Drive' }, { id: folderId, name: folderName }];
        }
    } catch (error) {
        console.error('Error fetching folder path:', error);
        folderPath = [{ id: 'root', name: 'My Drive' }, { id: folderId, name: folderName }];
    }

    currentFolderId = folderId;
    // Save to recent folders for quick access later
    saveRecentFolder(folderId, folderName, [...folderPath]);
    await loadFolderContents(folderId);
}

// Update breadcrumb display
function updateBreadcrumb() {
    const pathContainer = document.getElementById('folder-path');
    const searchInput = document.getElementById('folder-search');
    const resultCountEl = document.getElementById('search-result-count');

    pathContainer.innerHTML = folderPath.map((f, i) =>
        `<span class="cursor-pointer hover:text-blue-600 ${i === folderPath.length - 1 ? 'font-semibold text-gray-800' : 'text-gray-500'}" onclick="navigateToFolder(${i})">${driveEscapeHtml(f.name)}</span>${i < folderPath.length - 1 ? '<span class="text-gray-400 mx-1">/</span>' : ''}`
    ).join('');

    // Hide result count when showing breadcrumb (not in search mode)
    if (resultCountEl) {
        resultCountEl.classList.add('hidden');
    }

    // Update search placeholder based on context
    if (searchInput) {
        const currentFolder = folderPath[folderPath.length - 1];
        if (currentFolderId === 'root') {
            searchInput.placeholder = 'Search all Google Drive...';
        } else {
            searchInput.placeholder = `Search in ${currentFolder?.name || 'folder'}...`;
        }
    }
}

// Load folder contents
async function loadFolderContents(folderId, preserveSearch = false) {
    const listContainer = document.getElementById('folder-list');
    const searchInput = document.getElementById('folder-search');

    // Preserve or restore search query
    if (!preserveSearch) {
        isSearchMode = false;
        // Restore saved search if we have one
        if (searchInput && savedSearchQuery) {
            searchInput.value = savedSearchQuery;
        }
    }

    // Show loading
    listContainer.innerHTML = '<div class="text-center py-8"><div class="animate-spin h-8 w-8 border-4 border-blue-500 border-t-transparent rounded-full mx-auto"></div><p class="mt-2 text-gray-500">Loading...</p></div>';

    // Update breadcrumb path
    updateBreadcrumb();

    try {
        const response = await fetch(`/api/google/folder/${folderId}/contents`);
        const data = await response.json();

        if (data.error) {
            listContainer.innerHTML = `<div class="text-center py-8 text-red-500">${driveEscapeHtml(data.error)}</div>`;
            currentFolderItems = [];
            return;
        }

        const items = data.items || [];

        // Sort: folders first, then files
        items.sort((a, b) => {
            if (a.isFolder && !b.isFolder) return -1;
            if (!a.isFolder && b.isFolder) return 1;
            return a.name.localeCompare(b.name);
        });

        // Store for filtering
        currentFolderItems = items;

        // Render items
        renderFolderItems(items);

        // If there's an active search query, trigger search in current folder
        if (savedSearchQuery && savedSearchQuery.length >= 2) {
            performGlobalSearch(savedSearchQuery, currentFolderId);
        }

    } catch (error) {
        console.error('Error loading folder:', error);
        listContainer.innerHTML = '<div class="text-center py-8 text-red-500">Error loading folder contents</div>';
        currentFolderItems = [];
    }
}

// Render folder items
function renderFolderItems(items) {
    const listContainer = document.getElementById('folder-list');

    if (items.length === 0) {
        listContainer.innerHTML = '<div class="text-center py-8 text-gray-500">No matching items found</div>';
        return;
    }

    listContainer.innerHTML = items.map(item => {
        const currentPath = folderPath.map(f => f.name).slice(1).join('/');
        const fullPath = currentPath ? `${currentPath}/${item.name}` : item.name;

        if (item.isFolder) {
            const isFolderSelected = browserSelectedFolders.has(item.id);
            return `
                <div class="flex items-center p-3 hover:bg-yellow-50 rounded-lg border-b border-gray-100 ${isFolderSelected ? 'bg-yellow-50 border-yellow-200' : ''}">
                    <div class="mr-3 flex-shrink-0">
                        <input type="checkbox" class="w-5 h-5 rounded border-gray-300 text-yellow-600 focus:ring-yellow-500"
                               ${isFolderSelected ? 'checked' : ''}
                               onclick="event.stopPropagation(); toggleBrowserFolderSelection('${item.id}', '${driveEscapeAttrJs(item.name)}')">
                    </div>
                    <div class="flex-1 flex items-center cursor-pointer" onclick="enterFolder('${item.id}', '${driveEscapeAttrJs(item.name)}')">
                        <div class="mr-3 flex-shrink-0">
                            <svg class="w-8 h-8 text-yellow-500" fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z"/></svg>
                        </div>
                        <div class="flex-1 min-w-0">
                            <p class="font-medium text-gray-800 truncate">${driveEscapeHtml(item.name)}</p>
                            <p class="text-xs text-gray-500">Folder ${isFolderSelected ? '• <span class="text-yellow-600 font-medium">Selected for upload</span>' : ''}</p>
                        </div>
                        <svg class="w-5 h-5 text-gray-400 flex-shrink-0 ml-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/></svg>
                    </div>
                </div>
            `;
        } else {
            const isSelected = browserSelectedFiles.has(item.id);
            return `
                <div class="flex items-center p-3 hover:bg-blue-50 rounded-lg cursor-pointer border-b border-gray-100 ${isSelected ? 'bg-blue-50 border-blue-200' : ''}"
                     onclick="toggleBrowserFileSelection('${driveEscapeAttrJs(item.id)}', '${driveEscapeAttrJs(item.name)}', '${driveEscapeAttrJs(item.type)}', '${driveEscapeAttrJs(fullPath)}', '${driveEscapeAttrJs(item.mimeType)}', ${item.size || 0}, '${driveEscapeAttrJs(item.thumbnailLink)}')">
                    <div class="mr-3 flex-shrink-0">
                        <input type="checkbox" class="w-5 h-5 rounded border-gray-300 text-blue-600" ${isSelected ? 'checked' : ''}>
                    </div>
                    <div class="mr-3 flex-shrink-0">
                        ${item.type === 'video'
                            ? '<svg class="w-8 h-8 text-purple-500" fill="currentColor" viewBox="0 0 20 20"><path d="M2 6a2 2 0 012-2h6a2 2 0 012 2v8a2 2 0 01-2 2H4a2 2 0 01-2-2V6zm12.553 1.106A1 1 0 0014 8v4a1 1 0 00.553.894l2 1A1 1 0 0018 13V7a1 1 0 00-1.447-.894l-2 1z"/></svg>'
                            : '<svg class="w-8 h-8 text-green-500" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M4 3a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V5a2 2 0 00-2-2H4zm12 12H4l4-8 3 6 2-4 3 6z" clip-rule="evenodd"/></svg>'
                        }
                    </div>
                    <div class="flex-1 min-w-0">
                        <p class="font-medium text-gray-800 truncate">${driveEscapeHtml(item.name)}</p>
                        <p class="text-xs text-gray-500">${item.type} • ${formatFileSize(item.size)}</p>
                    </div>
                    ${isSelected ? '<svg class="w-5 h-5 text-blue-600 flex-shrink-0" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clip-rule="evenodd"/></svg>' : ''}
                </div>
            `;
        }
    }).join('');

    updateBrowserSelectedCount();
}

// Toggle file selection in browser
function toggleBrowserFileSelection(id, name, type, path, mimeType, size, thumbnailLink) {
    if (browserSelectedFiles.has(id)) {
        browserSelectedFiles.delete(id);
    } else {
        browserSelectedFiles.set(id, { id, name, type, path, mimeType, size, thumbnailLink });
    }
    renderFolderItems(currentFolderItems);
    updateBrowserSelectedCount();
}

// Toggle folder selection in browser
function toggleBrowserFolderSelection(id, name) {
    if (browserSelectedFolders.has(id)) {
        browserSelectedFolders.delete(id);
    } else {
        browserSelectedFolders.set(id, { id, name });
    }
    renderFolderItems(currentFolderItems);
    updateBrowserSelectedCount();
}

// Update browser selected count
function updateBrowserSelectedCount() {
    const countEl = document.getElementById('browser-selected-count');
    const addBtn = document.getElementById('add-selected-files-btn');
    const fileCount = browserSelectedFiles.size;
    const folderCount = browserSelectedFolders.size;
    const totalCount = fileCount + folderCount;

    if (!countEl || !addBtn) return;

    if (totalCount > 0) {
        let text = '';
        if (folderCount > 0 && fileCount > 0) {
            text = `${folderCount} folder${folderCount > 1 ? 's' : ''} + ${fileCount} file${fileCount > 1 ? 's' : ''} selected`;
        } else if (folderCount > 0) {
            text = `${folderCount} folder${folderCount > 1 ? 's' : ''} selected`;
        } else {
            text = `${fileCount} file${fileCount > 1 ? 's' : ''} selected`;
        }
        countEl.textContent = text;
        countEl.classList.remove('hidden');
        addBtn.classList.remove('hidden');
        addBtn.textContent = folderCount > 0 ? 'Add Selected' : 'Add Selected Files';
    } else {
        countEl.classList.add('hidden');
        addBtn.classList.add('hidden');
    }
}

// Add selected files and folders from browser to queue
async function addSelectedFilesToQueue() {
    const hasFiles = browserSelectedFiles.size > 0;
    const hasFolders = browserSelectedFolders.size > 0;

    if (!hasFiles && !hasFolders) return;

    closeFolderBrowser();

    // Disable button during operation
    isScanningDrive = true;
    setDriveButtonEnabled(false);

    // Show loading toast
    showToast('Scanning folders (this may take a while for large folders)...', 'loading');

    try {
        let allFiles = [];

        // First, add individually selected files
        if (hasFiles) {
            allFiles = Array.from(browserSelectedFiles.values());
        }

        // Then, fetch files from selected folders (in parallel)
        if (hasFolders) {
            const folderIds = Array.from(browserSelectedFolders.keys());

            try {
                const folderPromises = folderIds.map(folderId => fetchFolderFilesData(folderId));
                const folderResults = await Promise.all(folderPromises);

                // Combine all folder files
                for (const files of folderResults) {
                    allFiles = allFiles.concat(files);
                }
            } catch (error) {
                console.error('Error fetching folder files:', error);
            }
        }

        // Deduplicate by file ID
        const uniqueFiles = Array.from(new Map(allFiles.map(f => [f.id, f])).values());

        if (uniqueFiles.length === 0) {
            showToast('No image or video files found.', 'error');
            return;
        }

        // Add files to queue as METADATA ONLY (no download yet)
        // Files will be downloaded one at a time during upload to prevent memory issues
        for (const file of uniqueFiles) {
            uploadQueue.push({
                file: null,  // Will be populated during upload
                googleFileId: file.id,  // Store Google Drive ID for later download
                name: file.name,
                mimeType: file.mimeType,
                parentFolder: getParentFolder(file.path),
                fullPath: file.path,
                type: file.type,
                status: 'queued',
                adId: null,
                thumbnailUrl: file.thumbnailLink || null,  // Use Google's thumbnail
                source: 'google_drive'
            });
        }

        // Clear selection
        clearBrowserSelection();

        // Auto-switch to Queue tab when new files are added
        if (uniqueFiles.length > 0) {
            activeQueueTab = 'queue';
        }

        renderQueue();
        showToast(`${uniqueFiles.length} files added to queue. Review before uploading.`, 'success', 4000);
        pulseQueueBadge();
    } finally {
        // Re-enable button
        isScanningDrive = false;
        setDriveButtonEnabled(true);
    }
}

// Extract parent folder from path
function getParentFolder(path) {
    if (!path) return '';
    const parts = path.split('/');
    if (parts.length <= 1) return '';
    return parts[parts.length - 2]; // Return immediate parent folder
}


// Filter folder items by search term
function filterFolderItems(searchTerm) {
    if (!searchTerm) {
        renderFolderItems(currentFolderItems);
        return;
    }

    const filtered = currentFolderItems.filter(item =>
        item.name.toLowerCase().includes(searchTerm)
    );
    renderFolderItems(filtered);
}

// Enter a subfolder
function enterFolder(folderId, folderName) {
    // Clear search state and hide pill when entering a folder
    isSearchMode = false;
    savedSearchQuery = '';
    currentSearchFolderId = null;
    const searchInput = document.getElementById('folder-search');
    if (searchInput) searchInput.value = '';
    const scopePill = document.getElementById('search-scope-pill');
    if (scopePill) scopePill.classList.add('hidden');

    currentFolderId = folderId;
    folderPath.push({ id: folderId, name: folderName });
    // Save to recent folders for quick access later
    saveRecentFolder(folderId, folderName, [...folderPath]);
    loadFolderContents(folderId);
}

// Navigate to a folder in the breadcrumb path
function navigateToFolder(index) {
    // Clear search state and hide pill when navigating via breadcrumb
    isSearchMode = false;
    savedSearchQuery = '';
    currentSearchFolderId = null;
    const searchInput = document.getElementById('folder-search');
    if (searchInput) searchInput.value = '';
    const scopePill = document.getElementById('search-scope-pill');
    if (scopePill) scopePill.classList.add('hidden');

    folderPath = folderPath.slice(0, index + 1);
    currentFolderId = folderPath[index].id;
    loadFolderContents(currentFolderId);
}

// Select current folder and fetch all files recursively
async function selectCurrentFolder() {
    // Determine which folder(s) to scan
    let folderIdsToScan = [];

    if (isSearchMode) {
        // In search mode - use selected folders, not currentFolderId
        if (browserSelectedFolders.size > 0) {
            folderIdsToScan = Array.from(browserSelectedFolders.keys());
        } else {
            // No folders selected in search mode - show error
            showToast('Please select a folder from the search results first.', 'warning', 4000);
            return;
        }
    } else {
        // Normal mode - use current folder
        folderIdsToScan = [currentFolderId];
    }

    closeFolderBrowser();

    // Disable button during operation
    isScanningDrive = true;
    setDriveButtonEnabled(false);
    showToast('Scanning folder (this may take a while for large folders)...', 'loading');

    try {
        // Fetch files from all selected folders
        let allFiles = [];
        for (const folderId of folderIdsToScan) {
            const files = await fetchFolderFilesData(folderId);
            allFiles = allFiles.concat(files);
        }

        // Deduplicate by file ID
        const uniqueFiles = Array.from(new Map(allFiles.map(f => [f.id, f])).values());

        if (uniqueFiles.length === 0) {
            showToast('No image or video files found.', 'error');
            return;
        }

        // Add files to queue as METADATA ONLY (no download yet)
        // Files will be downloaded one at a time during upload to prevent memory issues
        for (const file of uniqueFiles) {
            uploadQueue.push({
                file: null,  // Will be populated during upload
                googleFileId: file.id,  // Store Google Drive ID for later download
                name: file.name,
                mimeType: file.mimeType,
                parentFolder: getParentFolder(file.path),
                fullPath: file.path,
                type: file.type,
                status: 'queued',
                adId: null,
                thumbnailUrl: file.thumbnailLink || null,  // Use Google's thumbnail
                source: 'google_drive'
            });
        }

        // Clear folder selection after successful scan
        browserSelectedFolders.clear();

        // Auto-switch to Queue tab when new files are added
        if (uniqueFiles.length > 0) {
            activeQueueTab = 'queue';
        }

        renderQueue();
        showToast(`${uniqueFiles.length} files added to queue. Review before uploading.`, 'success', 4000);
        pulseQueueBadge();
    } finally {
        // Re-enable button
        isScanningDrive = false;
        setDriveButtonEnabled(true);
    }
}

// Fetch folder files from backend (recursive)
async function fetchFolderFilesData(folderId) {
    try {
        const response = await fetch(`/api/google/folder/${folderId}/files`);
        const data = await response.json();
        return data.files || [];
    } catch (error) {
        console.error('Error fetching folder files:', error);
        return [];
    }
}

// ============ Utility Functions ============
function formatFileSize(bytes) {
    if (!bytes) return '-';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    return (bytes / (1024 * 1024 * 1024)).toFixed(1) + ' GB';
}

// Start
init();
