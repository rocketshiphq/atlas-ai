"""
Google OAuth and Drive routes for Atlas.

Contains:
- OAuth authentication flow (/auth, /callback, /status, /logout)
- Drive file operations (/folder, /search, /file)
- Helper functions for token management
"""
import asyncio
import json
import logging
import uuid
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from http_headers import content_disposition_attachment
from config import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    GOOGLE_NEW_CONNECTION_CLIENT,
    GOOGLE_TEAM_CLIENT_ID,
    GOOGLE_TEAM_CLIENT_SECRET,
    GOOGLE_REDIRECT_URI,
    GOOGLE_SCOPES,
    GOOGLE_API_KEY,
)
from session_manager import (
    get_session_id,
    get_session_data,
    SessionConflictError,
    set_oauth_start_session_data,
    session_store,
)

# Create router
router = APIRouter(prefix="/api/google", tags=["google"])

# Logger
logger = logging.getLogger(__name__)

# Cap consecutive Google Drive 429 (rate-limit) retries so a persistently
# throttled account degrades to partial results instead of hanging the request
# in an unbounded sleep-retry loop.
MAX_GOOGLE_429_RETRIES = 5


# ============ Helper Functions ============

def new_connection_client_id():
    return {"legacy": GOOGLE_CLIENT_ID, "team": GOOGLE_TEAM_CLIENT_ID}.get(
        GOOGLE_NEW_CONNECTION_CLIENT
    )


def client_secret_for(client_id):
    # Match the actual ID saved with the grant, even after a selector change.
    if not client_id or GOOGLE_CLIENT_ID == GOOGLE_TEAM_CLIENT_ID:
        return None
    if client_id == GOOGLE_CLIENT_ID:
        return GOOGLE_CLIENT_SECRET
    if client_id == GOOGLE_TEAM_CLIENT_ID:
        return GOOGLE_TEAM_CLIENT_SECRET
    return None


async def refresh_google_token(request: Request) -> Optional[str]:
    """Refresh using only the client that issued this grant."""
    session_id = get_session_id(request)
    if not session_id:
        return None
    session = session_store.get(session_id)
    refresh_token = session.get("google_refresh_token")
    client_id = session.get("google_client_id", GOOGLE_CLIENT_ID)
    secret = client_secret_for(client_id)
    if not refresh_token or not secret:
        return None

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": client_id,
                    "client_secret": secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            response.raise_for_status()
            token_data = response.json()

        access_token = token_data.get("access_token")
        if not access_token or "error" in token_data:
            return None
        try:
            session_store.update(
                session_id, {"google_access_token": access_token, "google_client_id": client_id},
                expected_fields={"google_client_id": session.get("google_client_id"),
                                 "google_refresh_token": refresh_token},
            )
        except SessionConflictError:
            # Another refresh may just have marked this legacy grant with its client ID.
            current = session_store.get(session_id)
            if current.get("google_client_id") == client_id and current.get("google_refresh_token") == refresh_token:
                return current.get("google_access_token")
            return None
        return access_token
    except Exception:
        logger.warning("Google token refresh failed")
        return None


async def get_valid_google_token(request: Request) -> Optional[str]:
    """Get a valid Google access token, refreshing if needed"""
    google_token = get_session_data(request, "google_access_token")

    if not google_token:
        return None

    # Test if token is still valid
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://www.googleapis.com/drive/v3/about",
                params={"fields": "user"},
                headers={"Authorization": f"Bearer {google_token}"}
            )
            if response.status_code == 200:
                return google_token
            elif response.status_code == 401:
                # Token expired, try to refresh
                logger.info("Google token expired, attempting refresh...")
                return await refresh_google_token(request)
            else:
                # Unexpected status: don't trust the current token — try a refresh.
                logger.warning(f"Unexpected Google token validation status {response.status_code}; attempting refresh")
                return await refresh_google_token(request)
    except Exception as e:
        # On a validation error, attempt a refresh rather than returning a token
        # we could not validate (which would fail the caller's real request too).
        logger.error(f"Error validating Google token: {e}; attempting refresh")
        try:
            return await refresh_google_token(request)
        except Exception as refresh_err:
            logger.error(f"Google token refresh also failed: {refresh_err}")
            return None


# ============ OAuth Endpoints ============

@router.get("/auth")
async def google_auth(request: Request):
    """Redirect user to Google OAuth"""
    client_id = new_connection_client_id()
    if not client_secret_for(client_id):
        raise HTTPException(status_code=503, detail="Google OAuth client unavailable")
    state = str(uuid.uuid4())
    set_oauth_start_session_data(
        request, "google_oauth_state", {"state": state, "client_id": client_id}
    )

    oauth_url = (
        f"https://accounts.google.com/o/oauth2/v2/auth?"
        f"client_id={client_id}"
        f"&redirect_uri={GOOGLE_REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={GOOGLE_SCOPES}"
        f"&access_type=offline"
        f"&prompt=consent"
        f"&state={state}"
    )

    return RedirectResponse(url=oauth_url)


@router.get("/callback")
async def google_callback(request: Request, code: str = None, error: str = None, error_description: str = None, state: str = None):
    """Handle Google OAuth callback"""
    logger.info("Google callback received: code_present=%s error_present=%s state_present=%s", bool(code), bool(error), bool(state))

    if error:
        logger.warning("Google OAuth provider returned an error")
        return RedirectResponse(url=f"/?google_error={error}")

    if not code:
        return RedirectResponse(url="/?google_error=no_code")

    # Verify state. Reject an empty stored_state explicitly: without the
    # `not stored_state` guard a forged callback with no state param yields
    # None == None and passes (login CSRF), matching routes/meta_oauth.py.
    stored_state = get_session_data(request, "google_oauth_state")
    # Older revisions saved only the nonce and could only start legacy consent.
    if isinstance(stored_state, dict):
        nonce = stored_state.get("state")
        client_id = stored_state.get("client_id")
    else:
        nonce, client_id = stored_state, GOOGLE_CLIENT_ID
    valid_state = bool(state) and state == nonce
    logger.info("Google OAuth callback state validation: valid=%s", valid_state)
    if not valid_state:
        return RedirectResponse(url="/?google_error=invalid_state")
    # Single-use: clear immediately so a captured state cannot be replayed.
    session_id = get_session_id(request)
    claimed = {"exchanging": state}
    try:
        session_store.update(session_id, "google_oauth_state", claimed,
                             expected_fields={"google_oauth_state": stored_state})
    except SessionConflictError:
        return RedirectResponse(url="/?google_error=invalid_state")
    secret = client_secret_for(client_id)
    if not secret:
        return RedirectResponse(url="/?google_error=client_unavailable")

    try:
        # Exchange code for tokens
        token_url = "https://oauth2.googleapis.com/token"
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": GOOGLE_REDIRECT_URI
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(token_url, data=data)
            token_data = response.json()

        if not response.is_success or "error" in token_data or not token_data.get("access_token"):
            logger.error("Google OAuth token exchange failed")
            return RedirectResponse(url="/?google_error=token_exchange_failed")

        if not token_data.get("refresh_token"):
            # Reconsent can select a different account even when the client is unchanged.
            # Keep the previous grant intact until Google issues a complete replacement.
            return RedirectResponse(url="/?google_error=retry_consent")

        session_store.update(
            session_id,
            {
                "google_access_token": token_data["access_token"],
                "google_refresh_token": token_data["refresh_token"],
                "google_client_id": client_id,
                "google_oauth_state": None,
            },
            expected_fields={"google_oauth_state": claimed},
        )

        logger.info("Google OAuth successful")
        return RedirectResponse(url="/?google_authenticated=true")

    except Exception:
        logger.error("Google OAuth callback failed")
        return RedirectResponse(url="/?google_error=callback_failed")


@router.get("/status")
async def get_google_auth_status(request: Request):
    """Check Google authentication status - fast, no token validation.

    Token validation happens on actual Drive operations, not here.
    This makes the status check instant (~1ms) instead of slow (~1-2s).
    """
    google_token = get_session_data(request, "google_access_token")

    return {
        "authenticated": bool(google_token),
        "expired": False,  # We'll find out if expired when they try to use it
        "client_id": (get_session_data(request, "google_client_id", GOOGLE_CLIENT_ID)
                      if google_token else new_connection_client_id()),
        "api_key": GOOGLE_API_KEY,
    }


@router.post("/logout")
async def google_logout(request: Request):
    """Clear Google session data"""
    # Clear Google-specific data from file storage
    session_id = get_session_id(request)
    if session_id:
        try:
            session_store.update(
                session_id,
                {"google_access_token": None, "google_refresh_token": None,
                 "google_client_id": None, "google_oauth_state": None},
                expected_fields={},
            )
        except SessionConflictError:
            pass  # Already expired or revoked.
    return {"success": True}


# ============ Drive Helper Functions ============

async def get_all_subfolder_ids(client, google_token: str, folder_id: str, max_depth: int = 5) -> set:
    """Recursively get all subfolder IDs within a folder (up to max_depth levels)"""
    folder_ids = set()
    folders_to_process = [(folder_id, 0)]

    while folders_to_process:
        current_id, depth = folders_to_process.pop(0)
        if depth >= max_depth:
            continue

        try:
            params = {
                "q": f"'{current_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false",
                "fields": "files(id)",
                "pageSize": 100,
                "access_token": google_token
            }

            response = await client.get(
                "https://www.googleapis.com/drive/v3/files",
                params=params
            )

            if response.status_code == 200:
                data = response.json()
                for folder in data.get("files", []):
                    fid = folder["id"]
                    if fid not in folder_ids:
                        folder_ids.add(fid)
                        folders_to_process.append((fid, depth + 1))
        except Exception as e:
            logger.warning(f"Error getting subfolders for {current_id}: {e}")
            continue

    return folder_ids


# ============ Drive Endpoints ============

@router.get("/folder/{folder_id}/files")
async def get_folder_files(folder_id: str, request: Request):
    """Recursively get all image/video files from a Google Drive folder"""
    google_token = await get_valid_google_token(request)

    if not google_token:
        raise HTTPException(status_code=401, detail="Google not authenticated")

    async def fetch_files_recursive(fid: str, path: str = "") -> list:
        """Recursively fetch files from folder"""
        files = []
        page_token = None

        async with httpx.AsyncClient(timeout=30.0) as client:
            retries_429 = 0
            while True:
                params = {
                    "q": f"'{fid}' in parents and trashed=false",
                    "fields": "nextPageToken,files(id,name,mimeType,size,thumbnailLink,webContentLink)",
                    "pageSize": 100,
                    "access_token": google_token
                }
                if page_token:
                    params["pageToken"] = page_token

                response = await client.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params=params
                )

                if response.status_code == 429:  # Rate limit
                    retries_429 += 1
                    if retries_429 > MAX_GOOGLE_429_RETRIES:
                        logger.warning(
                            f"Google Drive rate limit persisted after {MAX_GOOGLE_429_RETRIES} "
                            f"retries; returning partial results for this folder"
                        )
                        break
                    await asyncio.sleep(min(2 ** retries_429, 30))  # capped exponential backoff
                    continue

                data = response.json()

                for file in data.get("files", []):
                    file_path = f"{path}/{file['name']}" if path else file['name']

                    if file["mimeType"] == "application/vnd.google-apps.folder":
                        # Recursively get files from subfolder
                        subfolder_files = await fetch_files_recursive(file["id"], file_path)
                        files.extend(subfolder_files)
                    else:
                        # Check if it's a supported media type
                        mime = file["mimeType"]
                        if mime.startswith("image/") or mime.startswith("video/"):
                            files.append({
                                "id": file["id"],
                                "name": file["name"],
                                "path": file_path,
                                "mimeType": mime,
                                "size": int(file.get("size", 0)),
                                "thumbnailLink": file.get("thumbnailLink"),
                                "type": "image" if mime.startswith("image/") else "video"
                            })

                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        return files

    try:
        files = await fetch_files_recursive(folder_id)
        logger.info(f"Found {len(files)} files in folder {folder_id}")
        return {"files": files, "total": len(files)}
    except Exception as e:
        logger.error(f"Error fetching folder files: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/folder/{folder_id}/contents")
async def get_folder_contents(folder_id: str, request: Request):
    """Get immediate contents of a folder (non-recursive, for browsing)"""
    google_token = await get_valid_google_token(request)

    if not google_token:
        raise HTTPException(status_code=401, detail="Google not authenticated")

    try:
        items = []
        page_token = None

        async with httpx.AsyncClient(timeout=30.0) as client:
            retries_429 = 0
            while True:
                params = {
                    "q": f"'{folder_id}' in parents and trashed=false",
                    "fields": "nextPageToken,files(id,name,mimeType,size,thumbnailLink,modifiedTime)",
                    "pageSize": 100,
                    "orderBy": "folder,name",
                    "access_token": google_token
                }
                if page_token:
                    params["pageToken"] = page_token

                response = await client.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params=params
                )

                if response.status_code == 429:  # Rate limit
                    retries_429 += 1
                    if retries_429 > MAX_GOOGLE_429_RETRIES:
                        logger.warning(
                            f"Google Drive rate limit persisted after {MAX_GOOGLE_429_RETRIES} "
                            f"retries; returning partial results for this folder"
                        )
                        break
                    await asyncio.sleep(min(2 ** retries_429, 30))  # capped exponential backoff
                    continue

                data = response.json()

                if "error" in data:
                    logger.error(f"Google Drive API error: {data['error']}")
                    raise HTTPException(status_code=400, detail=data["error"].get("message", "Unknown error"))

                for file in data.get("files", []):
                    is_folder = file["mimeType"] == "application/vnd.google-apps.folder"
                    mime = file["mimeType"]

                    # Include folders and supported media types
                    if is_folder or mime.startswith("image/") or mime.startswith("video/"):
                        items.append({
                            "id": file["id"],
                            "name": file["name"],
                            "mimeType": mime,
                            "isFolder": is_folder,
                            "size": int(file.get("size", 0)) if not is_folder else None,
                            "thumbnailLink": file.get("thumbnailLink"),
                            "type": "folder" if is_folder else ("image" if mime.startswith("image/") else "video")
                        })

                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        # Sort: folders first, then files
        items.sort(key=lambda x: (0 if x["isFolder"] else 1, x["name"].lower()))

        logger.info(f"Found {len(items)} items in folder {folder_id}")
        return {"items": items, "total": len(items)}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching folder contents: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/search")
async def search_google_drive(request: Request, q: str = "", folder_id: str = None, type: str = None):
    """Search Google Drive for folders and files matching query, optionally within a specific folder and filtered by type"""
    google_token = await get_valid_google_token(request)

    if not google_token:
        raise HTTPException(status_code=401, detail="Google not authenticated")

    if not q or len(q) < 2:
        return {"items": [], "total": 0}

    try:
        items = []
        page_token = None
        parent_ids = set()

        # Build mimeType filter based on type parameter
        type_filter = ""
        if type == "folder":
            type_filter = " and mimeType='application/vnd.google-apps.folder'"
        elif type == "video":
            type_filter = " and mimeType contains 'video/'"
        elif type == "image":
            type_filter = " and mimeType contains 'image/'"

        async with httpx.AsyncClient(timeout=30.0) as client:
            # Search for folders and image/video files containing the query
            # If folder_id is provided, search recursively within that folder
            if folder_id and folder_id != 'root':
                # First get all subfolder IDs recursively
                all_folder_ids = await get_all_subfolder_ids(client, google_token, folder_id)
                all_folder_ids.add(folder_id)  # Include the folder itself
                # Build query with parent filter
                parent_filter = " or ".join([f"'{fid}' in parents" for fid in all_folder_ids])
                search_query = f"name contains '{q}' and trashed=false{type_filter} and ({parent_filter})"
            else:
                search_query = f"name contains '{q}' and trashed=false{type_filter}"

            retries_429 = 0
            while True:
                params = {
                    "q": search_query,
                    "fields": "nextPageToken,files(id,name,mimeType,size,thumbnailLink,parents)",
                    "pageSize": 50,
                    "access_token": google_token
                }
                if page_token:
                    params["pageToken"] = page_token

                response = await client.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params=params
                )

                if response.status_code == 429:  # Rate limit
                    retries_429 += 1
                    if retries_429 > MAX_GOOGLE_429_RETRIES:
                        logger.warning(
                            f"Google Drive rate limit persisted after {MAX_GOOGLE_429_RETRIES} "
                            f"retries; returning partial results for this folder"
                        )
                        break
                    await asyncio.sleep(min(2 ** retries_429, 30))  # capped exponential backoff
                    continue

                data = response.json()

                if "error" in data:
                    logger.error(f"Google Drive search error: {data['error']}")
                    raise HTTPException(status_code=400, detail=data["error"].get("message", "Search failed"))

                for file in data.get("files", []):
                    is_folder = file["mimeType"] == "application/vnd.google-apps.folder"
                    mime = file["mimeType"]

                    # Include folders and supported media types
                    if is_folder or mime.startswith("image/") or mime.startswith("video/"):
                        file_parents = file.get("parents", [])
                        parent_ids.update(file_parents)
                        items.append({
                            "id": file["id"],
                            "name": file["name"],
                            "mimeType": mime,
                            "isFolder": is_folder,
                            "size": int(file.get("size", 0)) if not is_folder else None,
                            "thumbnailLink": file.get("thumbnailLink"),
                            "type": "folder" if is_folder else ("image" if mime.startswith("image/") else "video"),
                            "parents": file_parents
                        })

                page_token = data.get("nextPageToken")
                if not page_token or len(items) >= 100:  # Limit results
                    break

            # Fetch parent folder names in parallel (much faster)
            parent_names = {"root": "My Drive"}
            parent_ids_to_fetch = [pid for pid in parent_ids if pid != "root"]

            if parent_ids_to_fetch:
                # Fetch all unique parents (increased from 20 to 100)
                parent_ids_to_fetch = list(parent_ids_to_fetch)[:100]

                async def fetch_parent_name(parent_id):
                    try:
                        resp = await client.get(
                            f"https://www.googleapis.com/drive/v3/files/{parent_id}",
                            params={
                                "fields": "name",
                                "access_token": google_token,
                                "supportsAllDrives": "true"
                            }
                        )
                        if resp.status_code == 200:
                            return parent_id, resp.json().get("name", "Unknown")
                        else:
                            logger.warning(f"Failed to fetch parent {parent_id}: status {resp.status_code}")
                    except Exception as e:
                        logger.warning(f"Error fetching parent {parent_id}: {e}")
                    return parent_id, "Unknown"

                # Fetch all parent names in parallel
                results = await asyncio.gather(*[fetch_parent_name(pid) for pid in parent_ids_to_fetch])
                for parent_id, name in results:
                    parent_names[parent_id] = name

            # Add path info to items
            for item in items:
                if item["parents"]:
                    parent_id = item["parents"][0]
                    item["parentName"] = parent_names.get(parent_id, "Unknown")
                    item["path"] = parent_names.get(parent_id, "Unknown")
                else:
                    item["parentName"] = "My Drive"
                    item["path"] = "My Drive"

        # Sort: folders first, then files
        items.sort(key=lambda x: (0 if x["isFolder"] else 1, x["name"].lower()))

        logger.info(f"Search for '{q}' found {len(items)} items")
        return {"items": items, "total": len(items), "query": q}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error searching Google Drive: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/folder/{folder_id}/path")
async def get_folder_path(folder_id: str, request: Request):
    """Get the full path (hierarchy) of a folder"""
    google_token = await get_valid_google_token(request)

    if not google_token:
        raise HTTPException(status_code=401, detail="Google not authenticated")

    if folder_id == "root":
        return {"path": [{"id": "root", "name": "My Drive"}]}

    try:
        path = []
        current_id = folder_id

        async with httpx.AsyncClient(timeout=30.0) as client:
            headers = {"Authorization": f"Bearer {google_token}"}

            # Traverse up the folder hierarchy (max 10 levels)
            for _ in range(10):
                response = await client.get(
                    f"https://www.googleapis.com/drive/v3/files/{current_id}",
                    params={
                        "fields": "id,name,parents",
                        "supportsAllDrives": "true"
                    },
                    headers=headers
                )

                if response.status_code != 200:
                    break

                data = response.json()
                path.insert(0, {"id": data["id"], "name": data["name"]})

                parents = data.get("parents", [])
                if not parents:
                    break

                current_id = parents[0]
                # Stop if we reached root or My Drive
                if current_id == "root":
                    break

            # Add root at the beginning only if not already there
            if not path or (path[0]["id"] != "root" and path[0]["name"] != "My Drive"):
                path.insert(0, {"id": "root", "name": "My Drive"})

        return {"path": path}

    except Exception as e:
        logger.error(f"Error getting folder path: {e}")
        return {"path": [{"id": "root", "name": "My Drive"}, {"id": folder_id, "name": "Unknown"}]}


@router.get("/file/{file_id}/content")
async def get_file_content(file_id: str, request: Request):
    """Get file content (binary) from Google Drive"""
    google_token = await get_valid_google_token(request)

    if not google_token:
        raise HTTPException(status_code=401, detail="Google not authenticated")

    # Client is NOT closed by a context manager: it must outlive this function so
    # the StreamingResponse can pull bytes lazily. It is closed by the BackgroundTask
    # on the success path, and explicitly in the except handlers on any error path.
    client = httpx.AsyncClient(timeout=300.0)  # 5 min for large videos
    headers = {"Authorization": f"Bearer {google_token}"}
    try:
        # Get file metadata first (small JSON; buffering it is fine).
        meta_response = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "name,mimeType,size", "supportsAllDrives": "true"},
            headers=headers,
        )
        if meta_response.status_code != 200:
            logger.error(f"Drive metadata read failed for {file_id}: status {meta_response.status_code}")
            raise HTTPException(status_code=meta_response.status_code, detail="Failed to read Drive file metadata")
        meta = meta_response.json()

        # Stream the content so a large file never fully materializes in server
        # memory (concurrent large downloads previously risked OOM).
        content_request = client.build_request(
            "GET",
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={
                "alt": "media",
                "supportsAllDrives": "true",
                "acknowledgeAbuse": "true",  # Allow downloading flagged files
            },
            headers=headers,
        )
        content_response = await client.send(content_request, stream=True)

        if content_response.status_code != 200:
            # Read + close the error body before raising (stream mode requires it).
            body = await content_response.aread()
            await content_response.aclose()
            if content_response.status_code == 403:
                try:
                    error_reason = json.loads(body).get("error", {}).get("message") or ""
                except (ValueError, AttributeError):
                    error_reason = ""
                error_reason = error_reason or "Access denied - file may require additional permissions"
                logger.error(f"403 error downloading file {file_id}: {error_reason}")
                raise HTTPException(status_code=403, detail=error_reason)
            logger.error(f"Error downloading file {file_id}: status {content_response.status_code}")
            raise HTTPException(status_code=content_response.status_code, detail="Failed to download file")

        # Close response + client on EVERY exit of the stream — success, a
        # mid-stream error, or a client disconnect (which raises inside the
        # generator). A plain BackgroundTask only runs after a *successful* full
        # send, so an aborted download would otherwise leak the httpx client.
        async def _stream_body():
            try:
                async for chunk in content_response.aiter_bytes():
                    yield chunk
            finally:
                await content_response.aclose()
                await client.aclose()

        response_headers = {"Content-Disposition": content_disposition_attachment(meta.get("name"))}
        if meta.get("size"):
            response_headers["Content-Length"] = str(meta["size"])
        return StreamingResponse(
            _stream_body(),
            media_type=meta.get("mimeType", "application/octet-stream"),
            headers=response_headers,
        )
    except HTTPException:
        await client.aclose()
        raise
    except Exception as e:
        await client.aclose()
        logger.error(f"Error downloading file: {e}")
        raise HTTPException(status_code=500, detail=str(e))
