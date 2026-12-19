import subprocess
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "index.html"
QUEUE_JS = ROOT / "static" / "queue.js"
DYNAMIC_JS = ROOT / "static" / "dynamic-ad-mode.js"
APP_JS = ROOT / "static" / "app.js"
LAUNCH_REVIEW_JS = ROOT / "static" / "launch-review.js"
UPLOAD_HANDLER_JS = ROOT / "static" / "upload-handler.js"


class LaunchReviewFrontendTest(unittest.TestCase):
    def test_searchable_select_refresh_preserves_filter_and_reopen_clears_it(self):
        script = textwrap.dedent(
            """
            const assert = require('node:assert/strict');
            const fs = require('node:fs');
            const vm = require('node:vm');
            const sandbox = { document: { addEventListener() {}, getElementById: () => null } };
            vm.createContext(sandbox);
            vm.runInContext(fs.readFileSync('static/ui-components.js', 'utf8'), sandbox);
            const select = vm.runInContext(`Object.assign(Object.create(SearchableSelect.prototype), {
              options: [{label:'Alpha', value:'a'}, {label:'Beta', value:'b'}],
              selectedValue: 'b', optionsContainer: { innerHTML: '', querySelectorAll: () => [] }, searchInput: { value: 'alp', focus() {} },
              input: { value: 'Beta' }, dropdown: { classList: {
                open: true, contains() { return this.open; },
                add() { this.open = true; }, remove() { this.open = false; },
              } }, renderOption: SearchableSelect.prototype.defaultRenderOption,
            })`, sandbox);
            select.searchInput.value = 'alp';
            select.filter(select.searchInput.value);
            select.setOptions([{label:'Alpha fresh', value:'a'}, {label:'Beta fresh', value:'b'}]);
            assert.match(select.optionsContainer.innerHTML, /Alpha fresh/);
            assert.doesNotMatch(select.optionsContainer.innerHTML, /Beta fresh/);
            assert.equal(select.selectedValue, 'b');
            select.toggle();
            assert.equal(select.searchInput.value, '');
            assert.equal(select.dropdown.classList.contains('open'), false);
            select.toggle();
            assert.equal(select.searchInput.value, '');
            assert.match(select.optionsContainer.innerHTML, /Alpha fresh/);
            assert.match(select.optionsContainer.innerHTML, /Beta fresh/);
            """
        )
        result = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_template_has_review_panel_and_script_order(self):
        html = TEMPLATE.read_text()

        self.assertIn('id="launch-review-panel"', html)
        self.assertIn('id="launch-review-content"', html)
        self.assertIn("Launch Review", html)
        self.assertIn('/static/launch-review.js', html)

        scripts = [
            line.strip()
            for line in html.splitlines()
            if line.strip().startswith('<script src="/static/')
        ]
        self.assertLess(
            next(i for i, line in enumerate(scripts) if "/static/dynamic-ad-mode.js" in line),
            next(i for i, line in enumerate(scripts) if "/static/launch-review.js" in line),
        )
        self.assertLess(
            next(i for i, line in enumerate(scripts) if "/static/launch-review.js" in line),
            next(i for i, line in enumerate(scripts) if "/static/queue.js" in line),
        )

    def test_review_hooks_render_without_upload_behavior_changes(self):
        queue_js = QUEUE_JS.read_text()
        dynamic_js = DYNAMIC_JS.read_text()
        app_js = APP_JS.read_text()

        self.assertIn("renderLaunchReview", queue_js)
        self.assertIn("renderLaunchReview", dynamic_js)
        self.assertIn("renderLaunchReview", app_js)
        self.assertNotIn("renderLaunchReview", Path(ROOT / "static" / "state.js").read_text())
        self.assertNotIn("renderLaunchReview", Path(ROOT / "static" / "google-drive.js").read_text())

        upload_click_section = Path(ROOT / "static" / "upload-handler.js").read_text()
        self.assertNotIn("renderLaunchReview", upload_click_section)

    def test_multiple_assets_suggest_dynamic_mode_without_enabling_it(self):
        helper_script = textwrap.dedent(
            """
            const fs = require('fs');
            const vm = require('vm');
            const code = fs.readFileSync('./static/dynamic-ad-mode.js', 'utf8');
            const checkbox = { checked: false };
            const toasts = [];
            const sandbox = {
              uploadQueue: [
                { status: 'queued', name: 'one.jpg' },
                { status: 'queued', name: 'two.jpg' }
              ],
              document: {
                getElementById: (id) => id === 'createDynamicAd' ? checkbox : null
              },
              showToast: (...args) => toasts.push(args),
              module: { exports: {} }
            };
            vm.createContext(sandbox);
            vm.runInContext(code, sandbox);
            sandbox.maybeSuggestDynamicAd();
            sandbox.maybeSuggestDynamicAd();
            if (checkbox.checked) throw new Error('suggestion silently enabled Dynamic Ad mode');
            if (toasts.length !== 1) throw new Error(`expected one suggestion, got ${toasts.length}`);
            if (!toasts[0][0].includes('Turn on')) throw new Error('suggestion is not explicit opt-in copy');
            """
        )
        result = subprocess.run(
            ["node", "-e", helper_script],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_launch_review_javascript_syntax_and_model(self):
        syntax = subprocess.run(
            ["node", "--check", str(LAUNCH_REVIEW_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        helper_script = textwrap.dedent(
            """
            const fs = require('fs');
            const vm = require('vm');
            const code = fs.readFileSync('./static/launch-review.js', 'utf8');
            const sandbox = {
              uploadQueue: [
                { status: 'queued', name: 'hook_916.mp4' },
                { status: 'queued', name: 'feed.jpg' },
                { status: 'success', name: 'done.jpg' }
              ],
              queueSelectedIndices: new Set([0]),
              isDynamicAdMode: () => true,
              getHeadlines: () => ['H1', 'H2'],
              getPrimaryTexts: () => [],
              templateSelect: { getValue: () => 'template_1' },
              adsetSelect: { getValue: () => '' },
              selectedPage: { id: 'page_1' },
              window: {},
              module: { exports: {} }
            };
            vm.createContext(sandbox);
            vm.runInContext(code, sandbox);
            const model = sandbox.getLaunchReviewModel();
            if (model.targetAssetCount !== 1) throw new Error('selected queued target count failed');
            if (model.queuedCount !== 2) throw new Error('queued count failed');
            if (model.estimatedAds !== 1) throw new Error('dynamic estimated ads failed');
            if (model.hasDynamicPlanRow || model.dynamicCombinations !== 0) {
              throw new Error('single-asset dynamic batch should not show dynamic combinations');
            }
            if (model.planRows.length !== 1 || model.planRows[0].kind !== 'individual') {
              throw new Error('single-asset dynamic batch plan should be individual');
            }
            if (model.planRows[0].name !== 'Dynamic Ad - 1 assets') throw new Error('batch ad name failed');
            if (!model.hasTemplate || model.hasAdset || !model.hasPage) throw new Error('readiness failed');
            if (model.placementCount !== 1) throw new Error('placement suffix detection failed');
            const validation = sandbox.getLaunchValidationRows(model);
            if (!validation.some(row => row.status === 'blocker' && row.label === 'Setup')) {
              throw new Error('missing setup validation failed');
            }
            if (!validation.some(row => row.status === 'advisory' && row.label === 'Single variants')) {
              throw new Error('single placement variant validation failed');
            }
            const readyAdset = sandbox.getLaunchReviewAdsetReadiness({
              id: 'adset_1',
              name: 'Ready Ad Set',
              status: 'ACTIVE',
              effective_status: 'ACTIVE',
              end_time: '2026-05-22T10:00:00+0000',
              campaign: { name: 'Campaign', effective_status: 'ACTIVE' }
            }, { now: new Date('2026-05-21T10:00:00Z') });
            if (readyAdset.status !== 'ready' || readyAdset.impact !== 'Ready') {
              throw new Error('ready adset readiness failed');
            }
            const pausedAdset = sandbox.getLaunchReviewAdsetReadiness({
              id: 'adset_2',
              name: 'Paused Ad Set',
              status: 'PAUSED',
              effective_status: 'PAUSED'
            }, { now: new Date('2026-05-21T10:00:00Z') });
            if (pausedAdset.status !== 'ready' || pausedAdset.impact !== 'Allowed') {
              throw new Error('paused adset should be allowed');
            }
            const endedAdset = sandbox.getLaunchReviewAdsetReadiness({
              id: 'adset_3',
              name: 'Ended Ad Set',
              status: 'ACTIVE',
              effective_status: 'ACTIVE',
              end_time: '2026-05-20T10:00:00+0000'
            }, { now: new Date('2026-05-21T10:00:00Z') });
            if (endedAdset.status !== 'blocker' || !endedAdset.detail.includes('ended on 2026-05-20 10:00 UTC')) {
              throw new Error('ended adset blocker failed');
            }
            const archivedAdset = sandbox.getLaunchReviewAdsetReadiness({
              id: 'adset_4',
              name: 'Archived Ad Set',
              effective_status: 'ARCHIVED'
            });
            if (archivedAdset.status !== 'blocker' || !archivedAdset.detail.includes('archived')) {
              throw new Error('archived adset blocker failed');
            }
            const archivedCampaign = sandbox.getLaunchReviewAdsetReadiness({
              id: 'adset_5',
              name: 'Child Ad Set',
              effective_status: 'ACTIVE',
              campaign: { name: 'Old Campaign', effective_status: 'DELETED' }
            });
            if (archivedCampaign.status !== 'blocker' || !archivedCampaign.detail.includes('Old Campaign')) {
              throw new Error('campaign status blocker failed');
            }
            const missingAdsetMetadata = sandbox.getLaunchReviewAdsetReadiness(null);
            if (missingAdsetMetadata.status !== 'advisory' || missingAdsetMetadata.impact !== 'Server check') {
              throw new Error('missing adset metadata should be advisory');
            }
            if (sandbox.escapeLaunchReviewHtml('<x>') !== '&lt;x&gt;') throw new Error('escape failed');

            sandbox.uploadQueue = [
              { status: 'queued', name: 'product_916.mp4' },
              { status: 'queued', name: 'product_feed.mp4' },
              { status: 'queued', name: 'solo_a.jpg' },
              { status: 'queued', name: 'solo_b.jpg' }
            ];
            sandbox.queueSelectedIndices = new Set();
            sandbox.isDynamicAdMode = () => true;
            sandbox.getHeadlines = () => ['H1'];
            sandbox.getPrimaryTexts = () => ['B1', 'B2'];
            const dynamicPlan = sandbox.getLaunchReviewModel();
            if (dynamicPlan.planRows.length !== 2) throw new Error('dynamic placement plan row count failed');
            if (dynamicPlan.estimatedAds !== 2) throw new Error('dynamic placement estimated ads failed');
            if (dynamicPlan.planRows[0].kind !== 'placement') throw new Error('placement group row missing');
            if (dynamicPlan.planRows[0].assetLabel !== '2 variants') throw new Error('placement variant count failed');
            if (dynamicPlan.planRows[1].kind !== 'dynamic') throw new Error('dynamic standalone row missing');
            if (!dynamicPlan.hasDynamicPlanRow) throw new Error('dynamic plan row flag failed');
            if (dynamicPlan.planRows[1].combinations !== 4) throw new Error('dynamic standalone combinations failed');
            if (dynamicPlan.dynamicCombinations !== 4) throw new Error('dynamic summary combinations failed');

            sandbox.isDynamicAdMode = () => false;
            const standardPlan = sandbox.getLaunchReviewModel();
            if (standardPlan.planRows.length !== 4) throw new Error('standard plan row count failed');
            if (!standardPlan.planRows.every(row => row.kind === 'individual')) {
              throw new Error('standard mode must not placement-group');
            }
            const standardValidation = sandbox.getLaunchValidationRows(standardPlan);
            if (!standardValidation.some(row => row.label === 'Placement suffixes' && row.impact === 'Individual ads')) {
              throw new Error('standard placement suffix validation failed');
            }

            sandbox.uploadQueue = [
              { status: 'queued', name: '_916.mp4' },
              { status: 'queued', name: '_feed.jpg' }
            ];
            sandbox.queueSelectedIndices = new Set();
            sandbox.isDynamicAdMode = () => true;
            const emptyBasePlan = sandbox.getLaunchReviewModel();
            if (emptyBasePlan.planRows.length !== 1 || emptyBasePlan.planRows[0].kind !== 'placement') {
              throw new Error('empty-base placement grouping must match backend');
            }

            sandbox.uploadQueue = [
              { status: 'queued', name: 'mixed.jpg' },
              { status: 'queued', name: 'mixed_916.mp4' },
              { status: 'queued', name: 'mixed_feed.jpg' }
            ];
            const mixedBasePlan = sandbox.getLaunchReviewModel();
            if (mixedBasePlan.planRows.length !== 1 || mixedBasePlan.planRows[0].kind !== 'placement') {
              throw new Error('mixed base asset placement grouping must match backend');
            }
            if (mixedBasePlan.planRows[0].assetNames.length !== 3) {
              throw new Error('mixed placement group should include no-suffix base asset');
            }

            sandbox.uploadQueue = Array.from({ length: 11 }, (_, index) => ({
              status: 'queued',
              name: `asset_${index}.jpg`
            }));
            sandbox.adsetSelect = { getValue: () => 'adset_1' };
            sandbox.getHeadlines = () => [];
            sandbox.getPrimaryTexts = () => [];
            const cappedPlan = sandbox.getLaunchReviewModel();
            const cappedValidation = sandbox.getLaunchValidationRows(cappedPlan);
            if (!cappedValidation.some(row => row.label === 'Dynamic asset cap' && row.impact === 'Will skip')) {
              throw new Error('dynamic cap validation failed');
            }
            if (!cappedValidation.some(row => row.label === 'Template copy' && row.impact === 'Uses template copy')) {
              throw new Error('template copy validation failed');
            }

            sandbox.adsetSelect = {
              getValue: () => 'adset_ended',
              getData: () => ({
                id: 'adset_ended',
                name: 'Ended Ad Set',
                status: 'ACTIVE',
                effective_status: 'ACTIVE',
                end_time: '2026-05-20T10:00:00+0000'
              })
            };
            const endedAdsetPlan = sandbox.getLaunchReviewModel();
            const endedValidation = sandbox.getLaunchValidationRows(endedAdsetPlan);
            if (!endedValidation.some(row => row.label === 'Target ad set' && row.status === 'blocker')) {
              throw new Error('model target adset blocker failed');
            }
            sandbox.adsetSelect = { getValue: () => 'adset_1' };

            const csvRows = sandbox.getLaunchPlanCsvRows(cappedPlan);
            if (csvRows.length !== 1) throw new Error('csv rows count failed');
            if (csvRows[0].readiness !== 'Ready') throw new Error('csv readiness failed');
            if (!csvRows[0].validation_summary.includes('advisories')) throw new Error('csv validation summary failed');
            if (!csvRows[0].notes.includes('10-asset cap')) throw new Error('csv notes failed');
            const escaped = sandbox.launchPlanRowsToCsv([
              {
                row: 1,
                type: 'placement',
                name: 'Name, "Quoted"',
                assets: 'one.jpg\\ntwo.jpg',
                asset_count: 2,
                mode: 'Placement group',
                notes: 'Line 1\\nLine 2',
                readiness: 'Blocked',
                validation_summary: '2 blockers'
              }
            ]);
            const expectedQuoted = String.fromCharCode(34) + 'Name, ' +
              String.fromCharCode(34) + String.fromCharCode(34) + 'Quoted' +
              String.fromCharCode(34) + String.fromCharCode(34) + String.fromCharCode(34);
            if (!escaped.includes(expectedQuoted)) throw new Error('csv quote escaping failed');
            if (!escaped.includes('"one.jpg\\ntwo.jpg"')) throw new Error('csv newline escaping failed');

            sandbox.uploadQueue = [];
            sandbox.selectedPage = null;
            sandbox.templateSelect = { getValue: () => '' };
            const emptyPlan = sandbox.getLaunchReviewModel();
            if (sandbox.getLaunchPlanCsvRows(emptyPlan).length !== 0) throw new Error('empty csv rows failed');

            const matrixCsv = [
              'Ad Name,Creative URL,Primary Text,Headline,URL,CTA,Post ID,Creative ID,Extra Column',
              '"Ad, One",https://cdn.example.com/a.jpg,"Line 1\\nLine 2",Hook,https://example.com,LEARN_MORE,post_1,creative_1,extra',
              'Duplicate,file.jpg,Body,Head,https://example.com,SHOP_NOW,,creative_2,extra',
              'Duplicate,,Body,Head,https://example.com,BAD_CTA,post_3,,extra',
              'Ad Four,www.example.com/four.jpg,Body,Head,https://,SIGN_UP,,,extra',
              'Ad Five,asset5.jpg,Body,Head,not url,Learn More,post_5,,extra',
              'Ad Six,asset6.jpg,Body,Head,https://example.com,NO_BUTTON,,creative_6,extra'
            ].join('\\n');
            const matrixPreview = sandbox.buildLaunchMatrixPreview('plan.csv', matrixCsv);
            if (matrixPreview.status !== 'loaded') throw new Error('matrix loaded state failed');
            if (matrixPreview.rowCount !== 6 || matrixPreview.columnCount !== 9) throw new Error('matrix counts failed');
            if (matrixPreview.previewRows.length !== 5) throw new Error('matrix preview cap failed');
            if (!matrixPreview.detectedColumns.creative_source || matrixPreview.detectedColumns.creative_source.header !== 'Creative URL') {
              throw new Error('creative column detection failed');
            }
            if (!matrixPreview.detectedColumns.destination_url || matrixPreview.detectedColumns.destination_url.header !== 'URL') {
              throw new Error('destination URL detection failed');
            }
            if (!matrixPreview.detectedColumns.post_id || matrixPreview.detectedColumns.post_id.header !== 'Post ID') {
              throw new Error('post id planning column detection failed');
            }
            if (matrixPreview.detectedColumns.creative_id) {
              throw new Error('creative id must not become a launch-planning column');
            }
            if (!matrixPreview.unmatchedHeaders.includes('Extra Column')) throw new Error('unmatched column failed');
            if (matrixPreview.unmatchedHeaders.includes('Creative ID')) throw new Error('creative id must not be shown as undetected');
            const issueLabels = matrixPreview.issues.map(issue => issue.label);
            for (const expected of ['Rows missing creative source', 'Duplicate ad names', 'Invalid destination URL', 'Unsupported CTA values']) {
              if (!issueLabels.includes(expected)) throw new Error(`missing matrix issue: ${expected}`);
            }
            if (!matrixPreview.previewRows[0].adName.includes('Ad, One')) throw new Error('quoted comma parse failed');
            if (!matrixPreview.previewRows[0].primaryText.includes('Line 1\\nLine 2')) throw new Error('quoted newline parse failed');
            if (matrixPreview.applyRows.length !== 6) throw new Error('matrix apply rows must include all data rows');
            if (matrixPreview.applyRows[0].creativeKey !== 'a.jpg') throw new Error('matrix URL creative key failed');
            if (!matrixPreview.idSignals.hasPostIdColumn || matrixPreview.idSignals.postIdRows !== 3) {
              throw new Error('post id signal count failed');
            }
            if (!matrixPreview.idSignals.hasCreativeIdColumn || matrixPreview.idSignals.creativeIdRows !== 3) {
              throw new Error('creative id signal count failed');
            }
            if (matrixPreview.idSignals.rowCount !== 6) throw new Error('id signal row count failed');

            const idSignalPreview = sandbox.buildLaunchMatrixPreview(
              'ids.csv',
              'Ad Name,Creative URL,Post ID,Creative ID\\nAd One,asset1.jpg,post_1,creative_1\\nAd Two,asset2.jpg,,creative_2\\nAd Three,asset3.jpg,post_3,\\nAd Four,asset4.jpg,,\\nAd Five,asset5.jpg,post_5,creative_5\\nAd Six,asset6.jpg,,\\n'
            );
            if (idSignalPreview.previewRows.length !== 5) throw new Error('id signal preview cap setup failed');
            if (idSignalPreview.idSignals.postIdRows !== 3 || idSignalPreview.idSignals.creativeIdRows !== 3 || idSignalPreview.idSignals.rowCount !== 6) {
              throw new Error('id signals must count full parsed rows');
            }

            const noIdSignalPreview = sandbox.buildLaunchMatrixPreview(
              'no-ids.csv',
              'Ad Name,Creative URL\\nAd One,asset1.jpg\\n'
            );
            if (noIdSignalPreview.idSignals.hasPostIdColumn || noIdSignalPreview.idSignals.hasCreativeIdColumn) {
              throw new Error('no id signal column state failed');
            }
            if (noIdSignalPreview.idSignals.postIdRows !== 0 || noIdSignalPreview.idSignals.creativeIdRows !== 0) {
              throw new Error('no id signal counts failed');
            }

            const genericUrlPreview = sandbox.buildLaunchMatrixPreview(
              'generic.csv',
              'Ad Name,URL\\nAd One,https://example.com\\n'
            );
            if (!genericUrlPreview.detectedColumns.destination_url) throw new Error('generic url must map to destination');
            if (genericUrlPreview.detectedColumns.creative_source) throw new Error('generic url must not map to creative');
            if (!genericUrlPreview.issues.some(issue => issue.label === 'Missing creative source column')) {
              throw new Error('generic url missing creative validation failed');
            }

            const unknownPreview = sandbox.buildLaunchMatrixPreview(
              'unknown.csv',
              'Foo,Bar\\nOne,Two\\n'
            );
            if (!unknownPreview.issues.some(issue => issue.label === 'No recognized columns')) {
              throw new Error('no recognized columns validation failed');
            }

            const emptyMatrix = sandbox.buildLaunchMatrixPreview('empty.csv', '');
            if (emptyMatrix.status !== 'empty-file') throw new Error('empty csv state failed');
            const malformedMatrix = sandbox.buildLaunchMatrixPreview('bad.csv', 'Ad Name,Creative\\n"Bad,asset.jpg');
            if (malformedMatrix.status !== 'parse-error') throw new Error('malformed csv state failed');

            const templateHeaders = [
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
            if (sandbox.module.exports.LAUNCH_MATRIX_TEMPLATE_COLUMNS.join(',') !== templateHeaders.join(',')) {
              throw new Error('template columns drifted');
            }
            const templateCsv = sandbox.getLaunchMatrixTemplateCsv();
            const templateRows = sandbox.parseLaunchMatrixCsv(templateCsv);
            if (templateRows[0].join(',') !== templateHeaders.join(',')) throw new Error('template header failed');
            if (templateRows.length !== 3) throw new Error('template sample row count failed');
            const ctaColumnIndex = templateRows[0].indexOf('cta');
            const sampleCtas = templateRows.slice(1).map(row => row[ctaColumnIndex]);
            if (!sampleCtas.every(value => sandbox.module.exports.LAUNCH_MATRIX_CTA_VALUES.has(value))) {
              throw new Error('template CTA sample must use supported values');
            }
            if (!templateCsv.includes('creative-image.jpg') || !templateCsv.includes('creative-video.mp4')) {
              throw new Error('template sample creative values failed');
            }

            const applyPlan = sandbox.getLaunchMatrixQueueApplyPlan(
              sandbox.buildLaunchMatrixPreview(
                'apply.csv',
                'Ad Name,Creative Source\\nHero Ad,https://cdn.example.com/folder/hero.jpg?download=1\\nVideo Ad,video.mp4\\nMissing Asset,missing.jpg\\n,noname.jpg\\nDuplicate One,duplicate.jpg\\nDuplicate Two,duplicate.jpg\\n'
              ),
              [
                { status: 'queued', name: 'hero.jpg', fullPath: 'Folder/hero.jpg' },
                { status: 'queued', name: 'video.mp4' },
                { status: 'success', name: 'missing.jpg' },
                { status: 'queued', name: 'noname.jpg' },
                { status: 'queued', name: 'duplicate.jpg' }
              ]
            );
            if (applyPlan.matchedCount !== 2) throw new Error('csv apply matched count failed');
            if (applyPlan.unmatchedRows.length !== 1) throw new Error('csv apply unmatched rows failed');
            if (applyPlan.missingNameRows.length !== 1) throw new Error('csv apply missing names failed');
            if (applyPlan.duplicateRows.length !== 2) throw new Error('csv apply duplicate rows failed');
            if (applyPlan.matchedRows[0].adName !== 'Hero Ad' || applyPlan.matchedRows[1].adName !== 'Video Ad') {
              throw new Error('csv apply matched names failed');
            }
            if (sandbox.normalizeLaunchMatrixAssetKey('https://x.test/path/Asset%20One.JPG?token=1') !== 'asset one.jpg') {
              throw new Error('asset key URL normalization failed');
            }
            const extensionlessPlan = sandbox.getLaunchMatrixQueueApplyPlan(
              sandbox.buildLaunchMatrixPreview('extensionless.csv', 'Ad Name,Creative Source\\nExtensionless,asset_without_ext\\n'),
              [{ status: 'queued', name: 'asset_without_ext.png' }]
            );
            if (extensionlessPlan.matchedCount !== 1) throw new Error('extensionless asset match failed');

            sandbox.uploadQueue = [
              { status: 'queued', name: 'plain.jpg' },
              { status: 'queued', name: 'custom.jpg', launchMatrixAdName: 'CSV Custom', launchMatrixRowNumber: 3 }
            ];
            sandbox.isDynamicAdMode = () => false;
            sandbox.templateSelect = { getValue: () => 'template_1' };
            sandbox.adsetSelect = { getValue: () => 'adset_1' };
            sandbox.selectedPage = { id: 'page_1' };
            const appliedNamePlan = sandbox.getLaunchReviewModel();
            if (appliedNamePlan.planRows[1].name !== 'CSV Custom') throw new Error('applied CSV name missing from launch plan');
            if (appliedNamePlan.planRows[1].detail !== 'CSV row 3') throw new Error('applied CSV row detail missing');
            if (sandbox.getLaunchPlanCsvRows(appliedNamePlan)[1].name !== 'CSV Custom') {
              throw new Error('applied CSV name missing from launch plan export');
            }
            if (sandbox.getLaunchMatrixAppliedQueueCount(sandbox.uploadQueue) !== 1) {
              throw new Error('applied queue count failed');
            }
            sandbox.window.launchMatrixPreviewState = sandbox.buildLaunchMatrixPreview('first.csv', 'Ad Name,Creative Source\\nFirst Name,custom.jpg\\n');
            sandbox.renderQueue = () => {};
            sandbox.renderLaunchReview = () => {};
            sandbox.showToast = () => {};
            sandbox.applyLaunchMatrixToQueue();
            if (sandbox.uploadQueue[1].launchMatrixAdName !== 'First Name') throw new Error('first csv apply failed');
            sandbox.window.launchMatrixPreviewState = sandbox.buildLaunchMatrixPreview('second.csv', 'Ad Name,Creative Source\\n,custom.jpg\\n');
            sandbox.applyLaunchMatrixToQueue();
            if (sandbox.uploadQueue[1].launchMatrixAdName) throw new Error('stale csv applied name was not cleared');
            sandbox.window.launchMatrixPreviewState = sandbox.buildLaunchMatrixPreview('third.csv', 'Ad Name,Creative Source\\nThird Name,custom.jpg\\n');
            sandbox.applyLaunchMatrixToQueue();
            if (sandbox.uploadQueue[1].launchMatrixAdName !== 'Third Name') throw new Error('second valid csv apply failed');

            const duplicateChecks = sandbox.getLaunchNamingChecks([
              { kind: 'individual', name: 'Same Name', assetNames: ['same_a.jpg'] },
              { kind: 'individual', name: 'Same Name', assetNames: ['same_b.jpg'] }
            ]);
            if (!duplicateChecks.some(check => check.kind === 'duplicate')) throw new Error('duplicate naming check failed');
            if (!duplicateChecks[0].tokens.includes('{asset_base}') || !duplicateChecks[0].tokens.includes('{date}')) {
              throw new Error('duplicate naming tokens failed');
            }
            const genericChecks = sandbox.getLaunchNamingChecks([
              { kind: 'dynamic', name: 'Dynamic Ad - 3 assets', assetNames: ['hero_916.jpg', 'hero_feed.jpg'] },
              { kind: 'placement', name: 'Placement group', assetNames: ['product_916.jpg', 'product_feed.jpg'] },
              { kind: 'individual', name: 'Untitled asset', assetNames: ['untitled.jpg'] }
            ]);
            if (genericChecks.filter(check => check.kind === 'generic').length !== 3) {
              throw new Error('generic naming checks failed');
            }
            if (!genericChecks.some(check => check.tokens.includes('{placement}'))) {
              throw new Error('placement naming token failed');
            }
            const tokenChecks = sandbox.getLaunchNamingChecks([
              { kind: 'individual', name: 'Clear Name', assetNames: ['clear.jpg'] }
            ]);
            if (tokenChecks.length !== 1 || tokenChecks[0].kind !== 'tokens') {
              throw new Error('token hint naming check failed');
            }
            if (sandbox.getLaunchNamingChecks([]).length !== 0) throw new Error('empty naming checks failed');

            const snapshotItems = sandbox.getLaunchReadinessSnapshotItems(cappedPlan, {
              status: 'loaded',
              rowCount: 24,
              issues: [{ label: 'One' }, { label: 'Two' }]
            });
            const snapshotByLabel = Object.fromEntries(snapshotItems.map(item => [item.label, item]));
            if (snapshotItems.length !== 6) throw new Error('snapshot item count failed');
            if (snapshotByLabel.Assets.value !== '11 queued') throw new Error('snapshot assets failed');
            if (snapshotByLabel.Plan.value !== '1 ad row' || snapshotByLabel.Plan.detail !== '~10 combinations') {
              throw new Error('snapshot plan failed');
            }
            if (snapshotByLabel.Setup.value !== 'Ready') throw new Error('snapshot setup failed');
            if (snapshotByLabel.Validation.value !== '3 advisories') throw new Error('snapshot validation failed');
            if (snapshotByLabel.Naming.value !== '1 advisory') throw new Error('snapshot naming failed');
            if (snapshotByLabel['CSV Preview'].value !== '24 rows' || snapshotByLabel['CSV Preview'].detail !== '2 issues; not queued') {
              throw new Error('snapshot csv loaded failed');
            }

            const selectedSnapshot = sandbox.getLaunchReadinessSnapshotItems(model, { status: 'idle' });
            const selectedSnapshotByLabel = Object.fromEntries(selectedSnapshot.map(item => [item.label, item]));
            if (selectedSnapshotByLabel.Assets.value !== '1/2 selected') throw new Error('snapshot selected assets failed');
            if (selectedSnapshotByLabel.Setup.value !== '1 missing') throw new Error('snapshot missing setup failed');
            if (selectedSnapshotByLabel['CSV Preview'].value !== 'No CSV' || selectedSnapshotByLabel['CSV Preview'].detail !== 'Not queued') {
              throw new Error('snapshot csv idle failed');
            }
            if (sandbox.getLaunchCsvPreviewSummary({ status: 'parse-error' }).value !== 'Parse error') {
              throw new Error('snapshot csv parse error failed');
            }
            if (sandbox.getLaunchCsvPreviewSummary({ status: 'empty-file' }).value !== 'Empty CSV') {
              throw new Error('snapshot csv empty failed');
            }
            """
        )
        helpers = subprocess.run(
            ["node", "-e", helper_script],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(helpers.returncode, 0, helpers.stderr)

    def test_upload_handler_launch_confirmation_helpers(self):
        syntax = subprocess.run(
            ["node", "--check", str(UPLOAD_HANDLER_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        helper_script = textwrap.dedent(
            """
            const fs = require('fs');
            const vm = require('vm');
            const code = fs.readFileSync('./static/upload-handler.js', 'utf8');
            const sandbox = {
              document: {
                addEventListener: () => {},
                getElementById: () => null
              },
              console: { log: () => {}, error: () => {} },
              module: { exports: {} },
              window: {}
            };
            vm.createContext(sandbox);
            vm.runInContext(code, sandbox);
            const helpers = sandbox.module.exports;

            const blocked = helpers.buildLaunchUploadPreflight({
              targetAssetCount: 0,
              estimatedAds: 0,
              isDynamic: false,
              validationRows: [
                { status: 'blocker', label: 'Setup', detail: 'Publishing Page missing' },
                { status: 'blocker', label: 'Target assets', detail: 'No queued assets targeted' }
              ],
              planRows: []
            }, { getNamingChecks: () => [] });
            if (blocked.canUpload) throw new Error('blocked preflight allowed upload');
            if (blocked.validationSummary !== '2 blockers') throw new Error('blocked validation summary failed');
            const blockedMessage = helpers.buildLaunchUploadBlockedMessage(blocked);
            if (!blockedMessage.includes('Launch Review blocked this upload')) throw new Error('blocked message missing lead');
            if (!blockedMessage.includes('Setup: Publishing Page missing')) throw new Error('blocked message missing setup');

            const advisory = helpers.buildLaunchUploadPreflight({
              targetAssetCount: 11,
              estimatedAds: 1,
              isDynamic: true,
              validationRows: [
                { status: 'ready', label: 'Setup', detail: 'Template, ad set, and page ready' },
                { status: 'advisory', label: 'Dynamic asset cap', detail: '1 standalone asset over limit' }
              ],
              planRows: [
                { kind: 'dynamic', name: 'Dynamic Ad - 11 assets' }
              ]
            }, {
              getNamingChecks: () => [{ kind: 'generic', label: 'Generic planned name' }],
              getAppliedCsvNameCount: () => 2
            });
            if (!advisory.canUpload) throw new Error('advisory preflight blocked upload');
            if (advisory.validationSummary !== '1 advisory') throw new Error('advisory validation summary failed');
            if (advisory.namingAdvisoryCount !== 1) throw new Error('naming advisory count failed');
            const advisoryMessage = helpers.buildLaunchUploadConfirmationMessage(advisory);
            for (const expected of [
              'Upload 11 assets and create 1 ad row.',
              'Mode: Dynamic Ad.',
              'Validation: 1 advisory.',
              'Naming: 1 advisory.',
              'CSV names: 2 applied; CSV rows will not upload.',
              'Warnings: Dynamic asset cap: 1 standalone asset over limit.'
            ]) {
              if (!advisoryMessage.includes(expected)) throw new Error(`missing confirmation copy: ${expected}`);
            }

            const clean = helpers.buildLaunchUploadPreflight({
              targetAssetCount: 1,
              estimatedAds: 1,
              isDynamic: false,
              validationRows: [{ status: 'ready', label: 'Setup', detail: 'Ready' }],
              planRows: [{ kind: 'individual', name: 'Ad One' }]
            }, { getNamingChecks: () => [{ kind: 'tokens' }] });
            if (!clean.canUpload || clean.namingAdvisoryCount !== 0) throw new Error('clean preflight failed');
            const cleanMessage = helpers.buildLaunchUploadConfirmationMessage(clean);
            if (!cleanMessage.includes('Naming: clear.')) throw new Error('clean naming copy failed');
            if (!cleanMessage.includes('Mode: Individual ads.')) throw new Error('individual mode copy failed');

            const fallback = helpers.buildLaunchUploadPreflight(null);
            if (!fallback.canUpload || fallback.available) throw new Error('missing review fallback failed');
            if (!helpers.buildLaunchUploadConfirmationMessage(fallback).includes('Launch Review summary is unavailable')) {
              throw new Error('missing review fallback copy failed');
            }
            if (helpers.getUploadItemAdName({ name: 'asset.jpg', launchMatrixAdName: 'CSV Planned Name' }) !== 'CSV Planned Name') {
              throw new Error('upload item applied name failed');
            }
            if (helpers.getUploadItemAdName({ name: 'asset.jpg' }) !== 'asset') {
              throw new Error('upload item default name failed');
            }
            """
        )
        helpers = subprocess.run(
            ["node", "-e", helper_script],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(helpers.returncode, 0, helpers.stderr)

    def test_upload_all_uses_launch_review_gate_before_upload_starts(self):
        js = UPLOAD_HANDLER_JS.read_text()
        handler = js[
            js.index("async function handleUploadAllClick"):
            js.index("// ============================================\n// Standard Upload")
        ]

        self.assertIn("buildLaunchUploadPreflight(getCurrentLaunchUploadReviewModel())", handler)
        self.assertIn("showLaunchUploadConfirmation", handler)
        self.assertIn("skipLaunchConfirmation", handler)
        self.assertIn("Upload to Meta", js)
        self.assertIn("white-space: pre-line", Path(ROOT / "static" / "styles.css").read_text())
        self.assertLess(handler.index("buildLaunchUploadPreflight"), handler.index("uploadBtn.disabled = true"))
        self.assertLess(handler.index("showLaunchUploadConfirmation"), handler.index("uploadBtn.disabled = true"))
        self.assertLess(handler.index("indicesToUpload.length === 0"), handler.index("uploadBtn.disabled = true"))

    def test_individual_launch_keeps_reviewed_items_when_queue_indices_shift(self):
        script = textwrap.dedent(
            """
            const assert = require('node:assert/strict');
            const fs = require('node:fs');
            const vm = require('node:vm');
            const uploadBtn = { addEventListener() {} };
            const requested = [];
            const queued = name => ({ name, file: { name }, status: 'queued' });
            const sandbox = {
              console: { error() {} },
              document: {
                addEventListener() {},
                getElementById: id => id === 'upload-all-btn' ? uploadBtn : null,
              },
              window: {},
              FormData: class extends Map { append(key, value) { this.set(key, value); } },
              uploadQueue: ['first.jpg', 'removed.jpg', 'second.jpg', 'unselected.jpg'].map(queued),
              queueSelectedIndices: new Set([0, 2]),
              selectedPage: { id: 'page' },
              templateSelect: { getValue: () => 'template' },
              adsetSelect: { getValue: () => 'adset' },
              isDynamicAdMode: () => false,
              renderQueue() {},
              saveUploadSession() {},
              setTimeout: callback => callback(),
              mutationFetch: async (_url, { body }) => {
                requested.push(body.get('file').name);
                if (requested.length === 1) sandbox.uploadQueue.splice(1, 1);
                return { text: async () => '{"success":true,"ad_id":"123"}' };
              },
            };
            vm.createContext(sandbox);
            vm.runInContext(fs.readFileSync('static/upload-handler.js', 'utf8'), sandbox);
            sandbox.handleUploadAllClick({ skipLaunchConfirmation: true }).then(() => {
              assert.deepEqual(requested, ['first.jpg', 'second.jpg']);
              assert.equal(sandbox.uploadQueue.at(-1).status, 'queued');
            }).catch(error => { console.error(error); process.exitCode = 1; });
            """
        )
        result = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_background_meta_lists_refresh_metadata_without_resetting_choices(self):
        script = textwrap.dedent(
            """
            const assert = require('node:assert/strict');
            const fs = require('node:fs');
            const vm = require('node:vm');
            const originalEnd = '2025-01-01T00:00:00Z';
            const freshEnd = '2099-01-01T00:00:00Z';
            const response = end_time => ({ ok: true, json: async () => ({
              ads: [{ id: 'original' }, { id: 'chosen' }],
              adsets: [{ id: 'original', end_time }, { id: 'chosen', end_time }],
              has_more: true,
            }) });
            let finishBackgroundLoad;
            const background = new Promise(resolve => { finishBackgroundLoad = resolve; });
            const renderedEndTimes = [];
            const sandbox = {
              console, document: { getElementById: () => null },
              localStorage: { getItem: () => 'original' },
              pages: [], selectedPage: { id: 'page' },
              handleTemplatePageSelection: async () => {},
              renderLaunchReview: () => renderedEndTimes.push(sandbox.adsetSelect.getData()?.end_time),
              fetch: url => url.includes('?') ? Promise.resolve(response(originalEnd)) : background,
            };
            vm.createContext(sandbox);
            vm.runInContext(fs.readFileSync('static/ui-components.js', 'utf8'), sandbox);
            const select = vm.runInContext(`() => Object.assign(
              Object.create(SearchableSelect.prototype), {
                input: {}, dropdown: { classList: { contains: () => false } },
                render() {}, setLoading() {}, setBackgroundLoading() {},
              },
            )`, sandbox);
            sandbox.templateSelect = select();
            sandbox.adsetSelect = select();
            vm.runInContext(fs.readFileSync('static/data-loaders.js', 'utf8'), sandbox);
            vm.runInContext('pagesLoadedResolve()', sandbox);
            const loading = sandbox.loadAdsAndAdsets();
            setImmediate(async () => {
              sandbox.templateSelect.setValue('chosen');
              sandbox.adsetSelect.setValue('chosen');
              assert.equal(sandbox.adsetSelect.getData().end_time, originalEnd);
              finishBackgroundLoad(response(freshEnd));
              await loading;
              assert.equal(sandbox.templateSelect.getValue(), 'chosen');
              assert.equal(sandbox.adsetSelect.getValue(), 'chosen');
              assert.equal(sandbox.adsetSelect.getData().end_time, freshEnd);
              assert.equal(renderedEndTimes.at(-1), freshEnd);
            });
            """
        )
        result = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_launch_review_is_frontend_only(self):
        js = LAUNCH_REVIEW_JS.read_text()

        self.assertNotIn("fetch(", js)
        for forbidden in ["method: 'POST'", 'method: "POST"', "FormData", "/api/upload", "/api/launches"]:
            self.assertNotIn(forbidden, js)
        for forbidden in ["localStorage", "sessionStorage"]:
            self.assertNotIn(forbidden, js)
        self.assertNotIn("uploadQueue =", js)
        self.assertNotIn("queueSelectedIndices =", js)
        for required in [
            "uploadQueue.filter(item => item.status === 'queued')",
            "Array.from(queueSelectedIndices || [])",
            "isDynamicAdMode",
            "getHeadlines",
            "getPrimaryTexts",
            "typeof templateSelect !== 'undefined'",
            "typeof adsetSelect !== 'undefined'",
            "typeof selectedPage !== 'undefined'",
            "getLaunchReviewSelectValue",
            "getLaunchReviewPlanRows",
            "getLaunchReviewPlacementPlan",
            "LAUNCH_REVIEW_PLACEMENT_PATTERNS",
            "Placement group",
            "Read-only preview of current Upload All behavior.",
            "getLaunchValidationRows",
            "Launch Validation",
            "Blocks upload",
            "Individual ads",
            "exportLaunchPlanCsv",
            "Export Launch Plan CSV",
            "getLaunchPlanCsvRows",
            "launchPlanRowsToCsv",
            "escapeLaunchPlanCsvCell",
            "download = `launch-plan-${timestamp}.csv`",
            "CSV Matrix Preview",
            "Read-only",
            "Not queued",
            "Apply to Queue",
            "Apply names",
            "Applies ad names only",
            "Copy, CTA, URL, Post ID, and Creative ID stay preview-only.",
            "applyLaunchMatrixToQueue",
            "getLaunchMatrixQueueApplyPlan",
            "normalizeLaunchMatrixAssetKey",
            "No CSV selected.",
            "CSV could not be previewed",
            "Choose another CSV",
            "Detected columns",
            "Not detected",
            "Preview rows",
            "Preview only. CSV rows are not queued and will not launch from here.",
            "handleLaunchMatrixCsvFile",
            "downloadLaunchMatrixTemplateCsv",
            "getLaunchMatrixTemplateCsv",
            "bulk-uploadr-template.csv",
            "Download template CSV",
            "Template CSV",
            "Existing ID signals",
            "Post ID rows",
            "Creative ID rows",
            "No Post ID or Creative ID columns detected",
            "Preview only. These IDs are not used by upload.",
            "getLaunchMatrixIdSignals",
            "Naming Checks",
            "Advisory only. Upload uses the Launch Plan names unchanged.",
            "No naming advisories.",
            "getLaunchNamingChecks",
            "isGenericLaunchPlanName",
            "getLaunchNamingTokens",
            "LAUNCH_NAMING_CHECK_VISIBLE_LIMIT",
            "launch-readiness-snapshot",
            "CSV Preview",
            "No CSV",
            "Not queued",
            "getLaunchReadinessSnapshotItems",
            "getLaunchCsvPreviewSummary",
            "getLaunchValidationCounts",
            "buildLaunchMatrixPreview",
            "parseLaunchMatrixCsv",
            "detectLaunchMatrixColumns",
            "LAUNCH_MATRIX_TEMPLATE_COLUMNS",
            "LAUNCH_MATRIX_CTA_VALUES",
        ]:
            self.assertIn(required, js)

        csv_feature = js[js.index("function renderLaunchMatrixPreview"):]
        self.assertNotIn("Import", csv_feature)
        self.assertNotIn("Ready to launch", csv_feature)
        self.assertNotIn("validated by Meta", csv_feature)
        self.assertNotIn("duplicate by Creative ID", csv_feature)
        self.assertNotIn("create from Post ID", csv_feature)
        self.assertNotIn("Launch rows", csv_feature)
        self.assertIn("Template CSV", csv_feature)

        id_signal_feature = js[js.index("function renderLaunchMatrixIdSignals"):]
        id_signal_feature = id_signal_feature[:id_signal_feature.index("function renderLaunchMatrixIssues")]
        self.assertNotIn("fetch", id_signal_feature)
        self.assertNotIn("localStorage", id_signal_feature)
        self.assertNotIn("sessionStorage", id_signal_feature)
        self.assertNotIn("uploadQueue", id_signal_feature)
        self.assertNotIn("launchMatrixPreviewState", id_signal_feature)
        self.assertNotIn("onclick", id_signal_feature)
        self.assertNotIn("<button", id_signal_feature)
        self.assertIn("Preview only. These IDs are not used by upload.", id_signal_feature)

        self.assertNotIn("'creative_id'", js[js.index("const LAUNCH_MATRIX_TEMPLATE_COLUMNS"):js.index("const LAUNCH_NAMING_CHECK_VISIBLE_LIMIT")])
        column_definitions = js[js.index("const LAUNCH_MATRIX_COLUMN_DEFINITIONS"):]
        column_definitions = column_definitions[:column_definitions.index("].map(definition")]
        self.assertNotIn("'creative_id'", column_definitions)

        naming_feature = js[js.index("function renderLaunchNamingChecks"):]
        naming_feature = naming_feature[:naming_feature.index("function getLaunchPlanCsvRows")]
        self.assertNotIn("uploadQueue", naming_feature)
        self.assertNotIn("launchMatrixPreviewState", naming_feature)
        self.assertNotIn("fetch", naming_feature)
        self.assertNotIn("localStorage", naming_feature)
        self.assertNotIn("sessionStorage", naming_feature)
        self.assertNotIn("URL tag", naming_feature)
        self.assertNotIn("UTM", naming_feature)
        self.assertNotIn("Apply", naming_feature)
        self.assertNotIn("Copy", naming_feature)
        self.assertIn("model.planRows", js)

        snapshot_feature = js[js.index("function renderLaunchReadinessSnapshot"):]
        snapshot_feature = snapshot_feature[:snapshot_feature.index("function launchReviewAdvisories")]
        self.assertNotIn("uploadQueue", snapshot_feature)
        self.assertNotIn("queueSelectedIndices", snapshot_feature)
        self.assertNotIn("fetch", snapshot_feature)
        self.assertNotIn("localStorage", snapshot_feature)
        self.assertNotIn("sessionStorage", snapshot_feature)
        self.assertNotIn("onclick", snapshot_feature)
        self.assertNotIn("<button", snapshot_feature)
        self.assertNotIn("Ready to launch", snapshot_feature)
        self.assertNotIn("Import", snapshot_feature)
        self.assertNotIn("Fix", snapshot_feature)
        self.assertNotIn("Apply", snapshot_feature)
        self.assertIn("launchMatrixPreviewState", snapshot_feature)
        self.assertIn("getLaunchNamingChecks(model.planRows || [])", snapshot_feature)

    def test_queue_shows_applied_csv_names(self):
        queue_js = QUEUE_JS.read_text()

        self.assertIn("CSV ad name:", queue_js)
        self.assertIn("CSV name", queue_js)
        self.assertIn("launchMatrixAdName", queue_js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
