// ============================================
// Preview Modal
// ============================================
// Handles the media preview modal for queue items.
//
// Dependencies:
// - uploadQueue (global from app.js)

// HTML-escape a Drive-sourced value before it enters innerHTML. Drive filenames
// and thumbnail URLs are attacker-influenceable; a name/url containing `">` would
// otherwise break out of the attribute and execute script. File-local + uniquely
// named so it never depends on another script's load order.
function previewEscapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]));
}

function openPreviewModal(index) {
    const item = uploadQueue[index];
    if (!item || !item.thumbnailUrl) return;

    const modal = document.getElementById('preview-modal');
    const container = document.getElementById('preview-modal-media-container');
    const filename = document.getElementById('preview-modal-filename');

    // Set filename (textContent is already safe — no escaping needed)
    filename.textContent = item.name;

    // Create media element. Escape both the URL and the name: they land inside
    // HTML attributes, so an unescaped `"` would let a crafted value break out.
    const safeUrl = previewEscapeHtml(item.thumbnailUrl);
    const safeName = previewEscapeHtml(item.name);
    if (item.type === 'video') {
        container.innerHTML = `<video src="${safeUrl}" class="preview-modal-media" controls autoplay></video>`;
    } else {
        container.innerHTML = `<img src="${safeUrl}" class="preview-modal-media" alt="${safeName}">`;
    }

    modal.classList.add('active');
    document.body.style.overflow = 'hidden';
}

function closePreviewModal(event) {
    // If called from backdrop click, only close if clicking the backdrop itself
    if (event && event.target !== event.currentTarget) return;

    const modal = document.getElementById('preview-modal');
    const container = document.getElementById('preview-modal-media-container');

    modal.classList.remove('active');
    document.body.style.overflow = '';

    // Stop video if playing
    setTimeout(() => {
        container.innerHTML = '';
    }, 200);
}

// Close modal on Escape key
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        const modal = document.getElementById('preview-modal');
        if (modal && modal.classList.contains('active')) {
            closePreviewModal();
        }
    }
});
