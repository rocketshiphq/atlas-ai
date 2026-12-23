import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from routes import meta_oauth


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "static" / "app.js"
ADMIN = ROOT / "static" / "workspace-admin.js"
LOADERS = ROOT / "static" / "data-loaders.js"
TEMPLATE = ROOT / "templates" / "index.html"
AUTH = ROOT / "routes" / "meta_oauth.py"
UPLOADS = ROOT / "static" / "upload-handler.js"
CREATE_FORMS = ROOT / "static" / "create-forms.js"
GOOGLE_DRIVE = ROOT / "static" / "google-drive.js"


class CommercialFrontendContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = APP.read_text()
        cls.admin = ADMIN.read_text()
        cls.loaders = LOADERS.read_text()
        cls.template = TEMPLATE.read_text()
        cls.auth = AUTH.read_text()
        cls.uploads = UPLOADS.read_text()
        cls.create_forms = CREATE_FORMS.read_text()
        cls.google_drive = GOOGLE_DRIVE.read_text()

    def test_page_credential_is_only_removed_from_legacy_storage(self):
        frontend = self.app + self.loaders
        self.assertIn("localStorage.removeItem('pageAccessToken')", self.loaders)
        self.assertNotIn("pageAccessToken", frontend.replace("localStorage.removeItem('pageAccessToken')", ""))
        self.assertNotIn("page_access_token", frontend)
        self.assertNotIn(".access_token", frontend)

    def test_status_is_the_first_network_authority_and_google_is_product_only(self):
        init_body = self._function_body(self.app, "init")
        status_body = self._function_body(self.app, "checkAuthStatus")
        product_body = self._function_body(self.app, "initializeProduct")

        self.assertIn("await checkAuthStatus()", init_body)
        self.assertNotIn("checkGoogleAuthStatus", init_body)
        self.assertIn("'/api/meta/status'", status_body)
        self.assertIn("product_read", status_body)
        self.assertIn("initializeProduct", status_body)
        self.assertNotIn("loadAccounts", status_body)
        for call in (
            "checkGoogleAuthStatus",
            "loadAccounts",
            "loadPages",
            "loadAdsAndAdsets",
            "loadUploadHistory",
        ):
            self.assertIn(call, product_body)

    def test_restricted_states_have_a_dedicated_non_product_shell(self):
        for element_id in (
            "commercial-section",
            "commercial-state-title",
            "commercial-state-message",
        ):
            self.assertIn(f'id="{element_id}"', self.template)
        self.assertIn("unavailable", self.app)
        self.assertIn("{{ATLAS_SUPPORT_LINE}}", self.template)
        import app_simple

        self.assertIn('href="mailto:support@example.com"', app_simple.get_frontend_html())


    def test_product_initialization_is_idempotent(self):
        product_body = self._function_body(self.app, "initializeProduct")
        self.assertIn("productInitializationPromise", product_body)
        self.assertIn("return productInitializationPromise", product_body)

    def test_independent_product_initializers_start_concurrently(self):
        body = self._function_body(self.app, "initializeProduct")
        script = r"""
            const assert = require('node:assert/strict');
            const commercialSection = null, appSection = null;
            const window = { location: { pathname: '/' } };
            let productInitializationPromise, selectedAccount;
            const selectedPage = null;
            const accountSelect = { setValue: () => {} };
            const called = [], finish = [];
            const pending = name => (...args) => {
                called.push(name);
                return new Promise((resolve, reject) => finish.push({ resolve, reject }));
            };
            const initWorkspaceAdmin = pending('admin');
            const checkGoogleAuthStatus = pending('google');
            const loadAccounts = pending('accounts');
            const loadPages = pending('pages');
            const loadAdsAndAdsets = pending('ads');
            const loadUploadHistory = () => called.push('history');
            const handleRoute = () => {};
        """
        script += "async function initializeProduct(data) {" + body + "}"
        script += r"""
            (async () => {
                const data = { account_id: 'synthetic-account' };
                const first = initializeProduct(data);
                const second = initializeProduct(data);
                await Promise.resolve();
                assert.equal(selectedAccount, data.account_id);
                assert.deepEqual(called.slice().sort(), ['accounts', 'admin', 'ads', 'google', 'pages']);
                for (const { resolve } of finish) resolve();
                await Promise.all([first, second]);
                assert.equal(called.filter(name => name === 'history').length, 1);

                productInitializationPromise = null;
                called.length = 0;
                finish.length = 0;
                const failing = initializeProduct(data);
                const rejected = assert.rejects(failing, /startup failed/);
                for (const { reject } of finish) reject(new Error('startup failed'));
                await rejected;
                assert(!called.includes('history'));
            })().catch(error => {
                console.error(error);
                process.exitCode = 1;
            });
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_restore_rejected_saved_page_still_loads_account(self):
        script = r"""
            const assert = require('node:assert/strict');
            let selectedAccount = null, selectedAccountCurrency = null;
            let selectedPage = { id: 'stale-page' };
            let pages = [];
            const storage = new Map([
                ['accountId', 'act_123'], ['pageId', 'stale-page'],
                ['pageAccessToken', 'old-browser-secret']
            ]);
            const localStorage = {
                getItem: key => storage.get(key),
                removeItem: key => storage.delete(key)
            };
            const accountSelect = {
                close() {}, setLoading() {}, setOptions() {},
                setValue() {}, clear() { throw new Error('valid account cleared'); }
            };
            let pageCleared = false;
            const pageSelect = {
                setLoading() {}, clear() { pageCleared = true; },
                setOptions: options => assert.equal(options.length, 2),
                setValue() { throw new Error('stale Page restored'); }
            };
            const called = [];
            let chooseAnotherAccount = false;
            const apiMutation = async (path, { body }) => {
                assert.equal(path, '/api/meta/select-account');
                called.push(body);
                if (chooseAnotherAccount) {
                    selectedAccount = 'act_456';
                    selectedPage = { id: 'other-page' };
                    storage.set('pageId', 'other-page');
                }
                return { response: { ok: !body.page_id, status: body.page_id ? 400 : 200 }, data: {} };
            };
            const fetch = async path => {
                called.push(path);
                if (path === '/api/meta/accounts') return { ok: true, json: async () => ({
                    accounts: [{ id: 'act_123', name: 'Synthetic', currency: 'USD' }]
                }) };
                assert.equal(path, '/api/meta/pages?account_id=act_123');
                return { ok: true, json: async () => ({
                    pages: [{ id: '1', name: 'First' }, { id: '2', name: 'Second' }]
                }) };
            };
        """
        script += self.loaders
        script += r"""
            loadAdsAndAdsets = async () => {
                await pagesLoadedPromise;
                called.push('ads');
            };
            (async () => {
                await loadAccounts();
                assert.deepEqual(called, [
                    '/api/meta/accounts',
                    { account_id: 'act_123', page_id: 'stale-page' },
                    { account_id: 'act_123', page_id: '' },
                    '/api/meta/pages?account_id=act_123',
                    'ads'
                ]);
                assert.equal(selectedAccount, 'act_123');
                assert.equal(selectedAccountCurrency, 'USD');
                assert.equal(selectedPage, null);
                assert.equal(pageCleared, true);
                assert.equal(storage.has('pageId'), false);
                assert.equal(storage.has('pageAccessToken'), false);

                // A newer choice must survive a late rejection of the restore.
                chooseAnotherAccount = true;
                selectedAccount = null;
                storage.set('pageId', 'stale-page');
                called.length = 0;
                await loadAccounts();
                assert.deepEqual(called, [
                    '/api/meta/accounts',
                    { account_id: 'act_123', page_id: 'stale-page' },
                ]);
                assert.equal(selectedAccount, 'act_456');
                assert.equal(selectedPage.id, 'other-page');
                assert.equal(storage.get('pageId'), 'other-page');
            })().catch(error => {
                console.error(error);
                process.exitCode = 1;
            });
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejected_page_save_clears_current_selection_and_keeps_newer_choice(self):
        script = r"""
            const assert = require('node:assert/strict');
            let selectedAccount = 'act_123', selectedPage = { id: '12' };
            let pages = [];
            const storage = new Map([['pageId', '12']]);
            const localStorage = {
                setItem: (key, value) => storage.set(key, value),
                removeItem: key => storage.delete(key)
            };
            const element = () => ({ textContent: '', value: '', classList: {
                hidden: true,
                add() { this.hidden = true; },
                remove() { this.hidden = false; }
            }});
            const warning = element();
            const document = { getElementById: () => warning };
            let cleared = 0, reviewed = 0, modalClosed = 0;
            const pageSelect = {
                clear: () => cleared++,
                setOptions() {}, setValue() {}
            };
            const renderLaunchReview = () => reviewed++;
            const closeAddPageModal = () => modalClosed++;
            const pageIdInput = { value: '42' }, pageIdError = element();
            const confirmPageBtn = { addEventListener: (_event, handler) => addPage = handler };
            let addPage;
            let resolveMutation;
            const apiMutation = (path, { body }) => {
                assert.equal(path, '/api/meta/select-account');
                assert.equal(body.account_id, 'act_123');
                assert(body.page_id);
                return new Promise(resolve => resolveMutation = resolve);
            };
            const fetch = async () => ({ ok: true, json: async () => ({
                page: { id: '42', name: 'Synthetic Page' }
            }) });
            const rejectPage = () => resolveMutation({
                response: { ok: false, status: 400 },
                data: { detail: 'Page unavailable for selected account' }
            });
        """
        script += "async function autoSaveSelection() {" + self._function_body(
            self.app, "autoSaveSelection"
        ) + "}\n"
        script += "function showPageFallback(warningMessage = null, { clearServer = true } = {}) {" + self._function_body(
            self.app, "showPageFallback"
        ) + "}\n"
        handler_start = "confirmPageBtn?.addEventListener('click', async () => {"
        script += handler_start + self.app.split(handler_start, 1)[1].split("// URL params handling", 1)[0]
        script += r"""
            (async () => {
                let saving = autoSaveSelection();
                rejectPage();
                assert.equal(await saving, false);
                assert.equal(selectedPage, null);
                assert.equal(storage.has('pageId'), false);
                assert.match(warning.textContent, /Page unavailable/);
                assert.equal(cleared, 1);
                assert.equal(reviewed, 1);

                selectedPage = { id: '12' };
                saving = autoSaveSelection();
                // Same ID selected again still represents a newer user choice.
                selectedPage = { id: '12' };
                const newerPage = selectedPage;
                storage.set('pageId', '12');
                rejectPage();
                assert.equal(await saving, false);
                assert.equal(selectedPage, newerPage);
                assert.equal(storage.get('pageId'), '12');
                assert.equal(cleared, 1);

                let adding = addPage();
                await new Promise(resolve => setImmediate(resolve));
                rejectPage();
                await adding;
                assert.equal(modalClosed, 0);
                assert.match(pageIdError.textContent, /Could not select/);
                assert.equal(selectedPage, null);
                assert.equal(storage.has('pageId'), false);
                assert.equal(confirmPageBtn.disabled, false);

                adding = addPage();
                await new Promise(resolve => setImmediate(resolve));
                resolveMutation({ response: { ok: true } });
                await adding;
                assert.equal(modalClosed, 1);
                assert.equal(selectedPage.id, '42');
                assert.equal(storage.get('pageId'), '42');
            })().catch(error => {
                console.error(error);
                process.exitCode = 1;
            });
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_csrf_mutation_helper_supports_json_formdata_and_same_origin_credentials(self):
        helper = self._function_body(self.app, "mutationFetch")
        self.assertIn("credentials: 'same-origin'", helper)
        self.assertIn("X-CSRF-Token", helper)
        self.assertIn("X-Atlas-Client-Version", helper)
        self.assertIn("body instanceof FormData", helper)
        self.assertIn("Content-Type", helper)
        self.assertIn("csrf_token", self.auth)

        self.assertIn("mutationFetch('/api/upload/file'", self.uploads)
        self.assertIn("mutationFetch('/api/upload/batch'", self.uploads)
        self.assertIn("apiMutation('/api/meta/adset/create'", self.create_forms)
        self.assertIn("apiMutation('/api/meta/campaign/create'", self.create_forms)
        self.assertIn("mutationFetch('/api/google/logout'", self.google_drive)

        combined = self.app + self.admin + self.loaders
        endpoints = ["/api/meta/logout", "/api/meta/select-account", "/api/workspace/admin/members"]
        for endpoint in endpoints:
            self.assertRegex(combined, rf"apiMutation\([^\n]*{re.escape(endpoint)}")

    def test_every_logout_control_is_wired_and_dom_ids_are_unique(self):
        self.assertGreaterEqual(self.template.count('class="logout-btn'), 2)
        self.assertEqual(self.template.count('id="logout-btn"'), 1)
        self.assertIn("querySelectorAll('.logout-btn')", self.app)


        script = """
            const assert = require('node:assert/strict');
            const classes = new Set(['hidden']);
            const appHeader = {
                classList: {
                    add: name => classes.add(name),
                    remove: name => classes.delete(name),
                },
            };
            const document = { getElementById: () => null };
            const window = { location: { pathname: '/' } };
            const appSection = null, commercialSection = null, loginSection = null;
            const hasCapability = (data, name) => data.workspace.capabilities[name];
            const initializeProduct = async () => {};
            let atlasCsrfToken, authenticated = false;
            const fetch = async () => ({
                ok: true,
                json: async () => ({
                    authenticated,
                    workspace: { capabilities: { product_read: true } },
                }),
            });
        """
        status_body = self._function_body(self.app, "checkAuthStatus")
        script += "async function checkAuthStatus() {" + status_body + "}"
        script += """
            (async () => {
                await checkAuthStatus();
                assert(classes.has('hidden'));
                authenticated = true;
                await checkAuthStatus();
                assert(!classes.has('hidden'));
            })().catch(error => {
                console.error(error);
                process.exitCode = 1;
            });
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_product_dom_and_script_boot_order_are_preserved(self):
        for element_id in (
            "app-section",
            "account-search-select",
            "page-search-select",
            "template-search-select",
            "adset-search-select",
            "upload-section",
        ):
            self.assertIn(f'id="{element_id}"', self.template)
        scripts = re.findall(r'<script src="([^"]+)"', self.template)
        self.assertEqual(scripts[-1].split("?", 1)[0], "/static/google-drive.js")
        self.assertNotIn("https://apis.google.com/js/api.js", scripts)
        self.assertNotIn("gapi.load", self.google_drive)
        local_scripts = [src for src in scripts if src.startswith("/static/")]
        # Every local script must carry the SAME cache-buster. Asserting the
        # shared-ness rather than one hardcoded literal keeps this test honest
        # across version bumps: a stale script left on the old version (the real
        # bug — users silently running mismatched JS) still fails it.
        versions = {
            src.split("?v=", 1)[1] if "?v=" in src else None for src in local_scripts
        }
        self.assertEqual(len(versions), 1, f"local scripts disagree on cache-buster: {versions}")
        self.assertIsNotNone(
            versions.pop(), "local scripts must carry a ?v= cache-buster"
        )


    def test_changed_javascript_parses(self):
        for path in (APP, ADMIN, LOADERS, CREATE_FORMS):
            result = subprocess.run(
                ["node", "--check", str(path)], capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_explicit_app_form_sends_same_identity_and_visible_daily_budget(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const elements = new Map();
function element(id) {
    if (!elements.has(id)) elements.set(id, {
        value: '', checked: false, handlers: {}, hidden: true,
        classList: { add() {}, remove() {}, toggle(name, value) { this[name] = value; } },
        addEventListener(name, callback) { this.handlers[name] = callback; }
    });
    return elements.get(id);
}
const calls = [];
const notices = [];
const context = vm.createContext({
    document: { getElementById: element },
    SearchableSelect: class {
        constructor(el) { this.el = el; }
        setOptions() {} setLoading() {}
        getValue() { return this.el === element('template-campaign-select') ? 'sourceCampaign' : 'sourceAdset'; }
    },
    campaigns: [{ id: 'sourceCampaign', name: 'Sleep App', objective: 'OUTCOME_APP_PROMOTION' }],
    adsets: [], selectedAccountCurrency: 'USD',
    adsetSelect: { options: [], setOptions() {}, setValue() {} },
    showToast(message) { throw new Error(message); },
    showSuccessModal(title, message) { notices.push(message); },
    async apiMutation(url, options) {
        calls.push({ url, body: options.body });
        return { response: { ok: true }, data: { campaign_id: 'newCampaign', adset_id: 'newAdset' } };
    }
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
(async () => {
    element('new-campaign-override-app').checked = true;
    element('new-campaign-optimization').value = 'APP_INSTALLS';
    await element('show-create-campaign-btn').handlers.click();
    assert.equal(element('new-campaign-budget-row').classList.hidden, false);
    assert.equal(element('new-campaign-optimization').value, 'COPY');
    assert.equal(element('new-campaign-optimization').disabled, true);
    element('new-campaign-name').value = 'Example App';
    element('new-campaign-adset-name').value = 'Example App US';
    element('new-campaign-daily-budget').value = '75';
    element('new-campaign-application-id').value = '1234567890123456';
    element('new-campaign-store-url').value = 'https://apps.apple.com/app/id1234567890';
    await element('create-campaign-btn').handlers.click();
    assert.equal(calls.length, 2);
    for (const call of calls) {
        assert.equal(call.body.application_id, '1234567890123456');
        assert.equal(call.body.object_store_url, 'https://apps.apple.com/app/id1234567890');
        assert.equal(call.body.custom_event_type, 'PURCHASE');
    }
    assert.equal(calls[0].body.optimization, 'COPY');
    assert.equal(calls[1].body.daily_budget, '75');
    assert.equal(calls[1].body.automatic_bidding, true);
    assert.equal(calls[1].body.optimization_goal, undefined);
    assert(!notices[0].includes('now active'));
    assert(notices[0].includes('campaign is paused'));
})().catch(error => { console.error(error); process.exit(1); });
"""
        result = subprocess.run(["node", "-e", script, str(CREATE_FORMS)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @staticmethod
    def _function_body(source, name):
        match = re.search(rf"(?:async\s+)?function\s+{name}\s*\([^)]*\)\s*\{{", source)
        if not match:
            raise AssertionError(f"function {name} not found")
        start = match.end()
        depth = 1
        quote = None
        escaped = False
        for index in range(start, len(source)):
            char = source[index]
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                continue
            if char in "'\"`":
                quote = char
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return source[start:index]
        raise AssertionError(f"function {name} is unterminated")


class AuthStatusCsrfContractTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_status_exposes_session_bound_csrf_token(self):
        values = {
            "access_token": "meta-token",
            "meta_user_id": "meta_1",
            "workspace_id": "workspace_1",
        }
        with patch.object(
            meta_oauth,
            "get_session_data",
            side_effect=lambda _request, key, default=None: values.get(key, default),
        ), patch.object(
            meta_oauth, "csrf_token_for_response", return_value="csrf-browser-token"
        ), patch.object(
            meta_oauth,
            "workspace_status_payload",
            return_value={"capabilities": {"product_read": False}},
        ):
            payload = await meta_oauth.get_auth_status(object())

        self.assertTrue(payload["authenticated"])
        self.assertEqual(payload["csrf_token"], "csrf-browser-token")
        self.assertFalse(payload["workspace"]["capabilities"]["product_read"])

    async def test_unauthenticated_status_does_not_issue_csrf_token(self):
        with patch.object(meta_oauth, "get_session_data", return_value=None), patch.object(
            meta_oauth, "csrf_token_for_response", side_effect=AssertionError("must not issue")
        ), patch.object(meta_oauth, "workspace_status_payload", return_value={}):
            payload = await meta_oauth.get_auth_status(object())

        self.assertFalse(payload["authenticated"])
        self.assertIsNone(payload["csrf_token"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
