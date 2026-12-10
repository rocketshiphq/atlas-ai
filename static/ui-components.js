// ============================================
// Toast Notification System
// ============================================
function uiEscapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]));
}

function showToast(message, type = 'info', duration = 5000) {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    const icons = {
        success: '<svg class="toast-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7"></path></svg>',
        error: '<svg class="toast-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path></svg>',
        warning: '<svg class="toast-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"></path></svg>',
        info: '<svg class="toast-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg>'
    };

    toast.innerHTML = `
        ${icons[type] || icons.info}
        <div class="toast-content"></div>
        <button type="button" class="toast-close" aria-label="Close notification">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path></svg>
        </button>
    `;
    const content = toast.querySelector('.toast-content');
    content.textContent = String(message ?? '');
    toast.querySelector('.toast-close')?.addEventListener('click', () => toast.remove());

    container.appendChild(toast);

    // Auto-remove after duration
    if (duration > 0) {
        setTimeout(() => {
            toast.style.animation = 'toast-out 0.3s ease-in forwards';
            setTimeout(() => toast.remove(), 300);
        }, duration);
    }

    return toast;
}

// ============================================
// Success Modal System
// ============================================
function showSuccessModal(title, message) {
    const modal = document.getElementById('success-modal');
    const titleEl = document.getElementById('success-modal-title');
    const messageEl = document.getElementById('success-modal-message');

    titleEl.textContent = title || 'Success!';
    messageEl.textContent = message || 'Your action was completed successfully.';

    modal.classList.add('active');

    // Close on Escape key
    const escHandler = (e) => {
        if (e.key === 'Escape') {
            closeSuccessModal();
            document.removeEventListener('keydown', escHandler);
        }
    };
    document.addEventListener('keydown', escHandler);
}

function closeSuccessModal() {
    const modal = document.getElementById('success-modal');
    modal.classList.remove('active');
}

// Warning Modal Functions
let warningModalCallback = null;

function showWarningModal(title, message, confirmText, onConfirm) {
    const modal = document.getElementById('warning-modal');
    document.getElementById('warning-modal-title').textContent = title;
    document.getElementById('warning-modal-message').textContent = message;
    document.getElementById('warning-modal-confirm').textContent = confirmText;
    warningModalCallback = onConfirm;
    modal.classList.add('active');
}

function closeWarningModal() {
    const modal = document.getElementById('warning-modal');
    modal.classList.remove('active');
    warningModalCallback = null;
}

// Warning modal confirm button handler
document.getElementById('warning-modal-confirm')?.addEventListener('click', () => {
    if (warningModalCallback) {
        warningModalCallback();
    }
    closeWarningModal();
});

// ============================================
// Searchable Select Component
// ============================================
class SearchableSelect {
    constructor(container, options = {}) {
        this.container = container;
        this.input = container.querySelector('.search-select-input');
        this.dropdown = container.querySelector('.search-select-dropdown');
        this.searchInput = container.querySelector('.search-select-search');
        this.optionsContainer = container.querySelector('.search-select-options');
        this.options = [];
        this.selectedValue = null;
        this.selectedData = null;
        this.onChange = options.onChange || (() => {});
        this.renderOption = options.renderOption || this.defaultRenderOption;

        this.init();
    }

    init() {
        this.input.addEventListener('click', () => this.toggle());
        this.searchInput.addEventListener('input', (e) => this.filter(e.target.value));
        document.addEventListener('click', (e) => {
            if (!this.container.contains(e.target)) this.close();
        });
    }

    setOptions(options) {
        this.options = options;
        this.render();
    }

    render(filter = '') {
        const filtered = this.options.filter(opt =>
            opt.label.toLowerCase().includes(filter.toLowerCase()) ||
            (opt.subtitle && opt.subtitle.toLowerCase().includes(filter.toLowerCase()))
        );

        let emptyMessage;
        if (this.options.length === 0) {
            // No data loaded at all - show helpful guidance
            emptyMessage = '<div class="search-select-empty p-4 text-center"><span class="text-gray-400 text-sm">No items available</span></div>';
        } else if (filtered.length === 0) {
            // User searched but no matches
            emptyMessage = '<div class="search-select-option text-gray-400">No results found</div>';
        }

        this.optionsContainer.innerHTML = emptyMessage
            || filtered.map(opt => this.renderOption(opt, opt.value === this.selectedValue)).join('');

        this.optionsContainer.querySelectorAll('.search-select-option[data-value]').forEach(el => {
            el.addEventListener('click', () => this.select(el.dataset.value));
        });
    }

    defaultRenderOption(opt, isSelected) {
        const statusBadge = opt.status ? `<span class="status-badge status-${opt.status === 'ACTIVE' ? 'active' : opt.status === 'PAUSED' ? 'paused' : 'other'}">${uiEscapeHtml(opt.status)}</span>` : '';
        return `
            <div class="search-select-option ${isSelected ? 'selected' : ''}" data-value="${uiEscapeHtml(opt.value)}">
                <div>${uiEscapeHtml(opt.label)}${statusBadge}</div>
                ${opt.subtitle ? `<div class="subtitle">${uiEscapeHtml(opt.subtitle)}</div>` : ''}
            </div>
        `;
    }

    select(value) {
        const option = this.options.find(o => o.value === value);
        if (option) {
            this.selectedValue = value;
            this.selectedData = option.data;
            this.input.value = option.label;
            this.close();
            this.onChange(value, option.data);
        }
    }

    getValue() {
        return this.selectedValue;
    }

    getData() {
        return this.selectedData;
    }

    setValue(value) {
        const option = this.options.find(o => o.value === value);
        if (option) {
            this.selectedValue = value;
            this.selectedData = option.data;
            this.input.value = option.label;
        }
    }

    // Reset to no selection. Used when prior selection has become stale or
    // unsafe to reuse (e.g. template's page is no longer accessible and
    // we must force the user to pick again).
    clear() {
        this.selectedValue = null;
        this.selectedData = null;
        this.input.value = '';
    }

    filter(term) {
        this.render(term);
    }

    toggle() {
        this.dropdown.classList.toggle('open');
        if (this.dropdown.classList.contains('open')) {
            this.searchInput.focus();
            this.render();
        }
    }

    open() {
        this.dropdown.classList.add('open');
        this.searchInput.focus();
    }

    close() {
        this.dropdown.classList.remove('open');
        this.searchInput.value = '';
    }

    setLoading(loading, message = null) {
        this.isLoading = loading;
        if (loading) {
            this.input.placeholder = message || 'Loading...';
            this.input.classList.add('bg-gray-100', 'cursor-wait');
            this.input.disabled = true;
        } else {
            this.input.placeholder = 'Search...';
            this.input.classList.remove('bg-gray-100', 'cursor-wait');
            this.input.disabled = false;
        }
    }

    setLoadingProgress(message) {
        if (this.isLoading) {
            this.input.placeholder = message;
        }
    }

    // Show loading indicator without disabling the dropdown
    setBackgroundLoading(loading, message = null) {
        this.isBackgroundLoading = loading;
        if (loading && message) {
            // Show loading badge next to the input
            if (!this.loadingBadge) {
                this.loadingBadge = document.createElement('span');
                this.loadingBadge.className = 'text-xs text-blue-600 ml-2 animate-pulse';
                this.input.parentNode.appendChild(this.loadingBadge);
            }
            this.loadingBadge.textContent = message;
            this.loadingBadge.style.display = 'inline';
        } else if (this.loadingBadge) {
            this.loadingBadge.style.display = 'none';
        }
    }

    clear() {
        this.selectedValue = null;
        this.selectedData = null;
        this.input.value = '';
    }
}
