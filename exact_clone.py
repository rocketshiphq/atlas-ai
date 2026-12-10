"""Paused copies of verified app ads, preserving the original Page post and IG identity."""
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import HTTPException
import httpx

from config import FACEBOOK_API_VERSION
from preflight import validate_account_for_upload, validate_target_adset_for_upload

CREATIVE_FIELDS = 'id,actor_id,object_story_spec,effective_object_story_id,instagram_user_id,url_tags,asset_feed_spec'
AD_FIELDS = f'id,name,account_id,adset_id,status,creative{{{CREATIVE_FIELDS}}}'


def store_identity(value):
    parsed = urlsplit(str(value or ''))
    if parsed.hostname not in {'itunes.apple.com', 'apps.apple.com'}:
        return None
    tail = parsed.path.rstrip('/').split('/')[-1]
    return tail if tail.startswith('id') and tail[2:].isdigit() else None


def identity(ad):
    creative = ad.get('creative') or {}
    story = creative.get('object_story_spec') or {}
    return (str(creative.get('actor_id') or story.get('page_id') or ''),
            str(creative.get('effective_object_story_id') or ''),
            str(creative.get('instagram_user_id') or story.get('instagram_user_id') or ''),
            creative.get('url_tags') or '')


async def clone_existing_app_ad(token, account_id, page_id, source_ad_id, adset_id, name, *, client=None):
    account_id = str(account_id or '').removeprefix('act_')
    if not all(str(value or '').isdigit() for value in (account_id, page_id, source_ad_id, adset_id)):
        raise HTTPException(400, 'Numeric account, Page, source ad and target ad-set IDs are required.')
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        raise HTTPException(400, 'An explicit ad name of at most 255 characters is required.')
    if client is None:
        async with httpx.AsyncClient(timeout=60) as owned:
            return await clone_existing_app_ad(token, account_id, page_id, source_ad_id, adset_id, name, client=owned)
    base = f'https://graph.facebook.com/{FACEBOOK_API_VERSION}/'
    headers = {'Authorization': 'Bearer '+token}

    async def get(path, fields, **params):
        response = await client.get(base+path, headers=headers, params={'fields':fields, **params})
        data = response.json()
        if not response.is_success or 'error' in data:
            raise HTTPException(400, 'Meta could not verify the requested clone: '+str(data.get('error', {}).get('message', 'read failed')))
        return data

    async def rows(path, fields):
        result = []
        after = None
        for _ in range(10):
            data = await get(path, fields, limit=100, **({'after':after} if after else {}))
            result.extend(data.get('data', []))
            if not data.get('paging', {}).get('next'):
                return result
            after = data.get('paging', {}).get('cursors', {}).get('after')
            if not after:
                break
        raise HTTPException(400, 'Could not finish the bounded clone-access/duplicate check.')

    await validate_account_for_upload(token, account_id)
    await validate_target_adset_for_upload(token, account_id, adset_id)
    source = await get(source_ad_id, AD_FIELDS)
    if source.get('creative', {}).get('asset_feed_spec'):
        raise HTTPException(400, 'Exact post copies do not support dynamic or multi-variant asset feeds.')
    expected = identity(source)
    if expected[0] != str(page_id) or not expected[1].startswith(str(page_id)+'_'):
        raise HTTPException(400, 'The selected Page must match the source ad and its existing post.')
    source_set = await get(source['adset_id'], 'promoted_object')
    target_set = await get(adset_id, 'id,account_id,promoted_object')
    a, b = source_set.get('promoted_object', {}), target_set.get('promoted_object', {})
    story = source.get('creative', {}).get('object_story_spec') or {}
    media = story.get('link_data') or story.get('video_data') or {}
    cta_value = (media.get('call_to_action') or {}).get('value') or {}
    source_link = media.get('link') or cta_value.get('link')
    cta_link = cta_value.get('link')
    if (str(target_set.get('account_id')) != account_id or not a.get('application_id')
        or a.get('application_id') != b.get('application_id')
        or a.get('custom_event_type') != b.get('custom_event_type')
        or not store_identity(a.get('object_store_url'))
        or store_identity(a.get('object_store_url')) != store_identity(b.get('object_store_url'))
        or store_identity(source_link) != store_identity(b.get('object_store_url'))
        or (cta_link and store_identity(cta_link) != store_identity(b.get('object_store_url')))):
        raise HTTPException(400, 'Exact copies require the same app, event and Apple store destination.')
    source_account = await get('act_'+source['account_id'], 'business')
    target_account = await get('act_'+account_id, 'business')
    page = await get(str(page_id), 'id,business,is_published')
    business = (source_account.get('business') or {}).get('id')
    if (not business or business != (target_account.get('business') or {}).get('id')
        or business != (page.get('business') or {}).get('id') or page.get('is_published') is not True):
        raise HTTPException(400, 'Source, destination and published Page must have the same verified business owner.')
    pages = await rows('me/accounts', 'id,tasks')
    if not any(str(p.get('id')) == str(page_id) and 'ADVERTISE' in p.get('tasks', []) for p in pages):
        raise HTTPException(403, 'The authenticated operator needs Advertise access to the source Page.')

    existing = [ad for ad in await rows(adset_id+'/ads', AD_FIELDS) if ad.get('name') == name]
    if existing:
        if len(existing) != 1 or identity(existing[0]) != expected or existing[0].get('status') != 'PAUSED':
            raise HTTPException(409, 'This ad name already exists with different identity or status; no duplicate created.')
        return {'success':True, 'ad_id':existing[0]['id'], 'ad_name':name, 'reused':True, 'status':'PAUSED'}

    creative = {'object_story_id':expected[1]}
    if expected[2]:
        creative['instagram_user_id'] = expected[2]
    if expected[3]:
        creative['url_tags'] = expected[3]
    # No retry of this mutation: an uncertain response must be reconciled by name first.
    try:
        response = await client.post(base+'act_'+account_id+'/ads', headers=headers,
            json={'name':name, 'adset_id':adset_id, 'creative':creative, 'status':'PAUSED'})
    except httpx.HTTPError:
        raise HTTPException(502, 'Meta creation outcome is uncertain. Read the target ad set before retrying.')
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, 'Meta creation response is unreadable. Read the target ad set before retrying.')
    if not response.is_success or not data.get('id'):
        raise HTTPException(400, 'Meta rejected the paused copy: '+str(data.get('error', {}).get('message', 'no ad ID returned')))
    ad_id = data['id']
    try:
        saved = await get(ad_id, AD_FIELDS)
    except (HTTPException, httpx.HTTPError, ValueError):
        return {'success':False, 'ad_id':ad_id, 'ad_name':name,
            'warning':'Copy was created paused but readback is unavailable. Inspect this ad; do not recreate it.'}
    if (identity(saved) != expected or saved.get('status') != 'PAUSED'
        or str(saved.get('account_id')) != account_id or str(saved.get('adset_id')) != str(adset_id)):
        return {'success':False, 'ad_id':ad_id, 'ad_name':name,
            'warning':'Copy was created paused but failed identity readback. Inspect this ad; do not recreate it.'}
    return {'success':True, 'ad_id':ad_id, 'ad_name':name, 'status':'PAUSED',
        'source_ad_id':source_ad_id, 'post_id':expected[1], 'page_id':page_id,
        'instagram_user_id':expected[2], 'verified_at':datetime.now(timezone.utc).isoformat()}
