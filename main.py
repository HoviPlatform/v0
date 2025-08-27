from typing import Optional

import json
import os
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()
load_dotenv()
V0_API_KEY = os.environ.get("V0_API_KEY")
if not V0_API_KEY:
    raise RuntimeError("V0_API_KEY not set in environment")
HEADERS = {"Authorization": f"Bearer {V0_API_KEY}"}

IDS_FILE = "landing_page_ids.json"


def save_ids_to_file(project_id: str, chat_id: str):
    data = {"project_id": project_id, "chat_id": chat_id}
    with open(IDS_FILE, "w") as f:
        json.dump(data, f)


def load_ids_from_file():
    if not os.path.exists(IDS_FILE):
        return None
    with open(IDS_FILE, "r") as f:
        return json.load(f)


class GenerateRequest(BaseModel):
    user_prompt: str
    # Optional: continue in an existing chat
    chat_id: Optional[str] = None
    # Optional: used when creating a brand-new project
    project_name: Optional[str] = None
    # Optional: extra control if you want to steer the model
    system: Optional[str] = None
    # NEW: toggle v0 features via modelConfiguration
    image_generations: Optional[bool] = False  # maps to modelConfiguration.imageGenerations
    thinking: Optional[bool] = False  # maps to modelConfiguration.thinking
    # (Optional) if you want to pick a specific model
    model_id: Optional[str] = "v0-1.5-md"  # maps to modelConfiguration.modelId


@app.post("/landing-page/generate")
def generate_or_continue(req: GenerateRequest):
    """
    If req.chat_id is provided -> continue the same chat (modify existing landing page).
    Else -> create a new project + chat (fresh landing page).
    Returns preview_url, files, chat_id, project_id.
    """
    # Build modelConfiguration only if something was set
    model_cfg = {}
    if req.model_id is not None:
        model_cfg["modelId"] = req.model_id
    if req.image_generations is not None:
        model_cfg["imageGenerations"] = req.image_generations
    if req.thinking is not None:
        model_cfg["thinking"] = req.thinking

    # CONTINUE EXISTING CHAT
    if req.chat_id:
        chat_id = req.chat_id

        # 1) Send a new message to the existing chat
        send_msg_url = f"https://api.v0.dev/v1/chats/{chat_id}/messages"
        payload = {"message": req.user_prompt,
                   "chatPrivacy": "public"}
        if req.system:
            payload["system"] = req.system
        if model_cfg:
            payload["modelConfiguration"] = model_cfg

        resp = requests.post(send_msg_url, headers=HEADERS, json=payload)
        if resp.status_code != 200:
            try:
                err = resp.json()
            except Exception:
                err = {"error": resp.text}
            raise HTTPException(status_code=500, detail={"msg": "Update via prompt failed", "v0": err})

        data = resp.json()
        latest = data.get("latestVersion") or data
        preview_url = latest.get("demoUrl")
        files = latest.get("files")

        # ensure we have/remember the project_id for this chat
        project_id = None
        ids = load_ids_from_file()
        if ids and ids.get("chat_id") == chat_id and "project_id" in ids:
            project_id = ids["project_id"]
        if not project_id:
            # fetch chat to discover project_id
            chat_get = requests.get(f"https://api.v0.dev/v1/chats/{chat_id}", headers=HEADERS)
            if chat_get.status_code != 200:
                raise HTTPException(status_code=500, detail="Prompt sent, but failed to read chat/project.")
            chat_obj = chat_get.json()
            project_id = chat_obj.get("projectId")
            if project_id:
                save_ids_to_file(project_id, chat_id)

        # fallback: if preview/files missing, refetch latest
        if not preview_url or files is None:
            chat_get = requests.get(f"https://api.v0.dev/v1/chats/{chat_id}", headers=HEADERS)
            if chat_get.status_code != 200:
                raise HTTPException(status_code=500, detail="Failed to retrieve latest version after prompt.")
            chat_obj = chat_get.json()
            preview_url = chat_obj["latestVersion"]["demoUrl"]
            files = chat_obj["latestVersion"]["files"]

        return {
            "preview_url": preview_url,
            "files": files,
            "chat_id": chat_id,
            "project_id": project_id,
        }

    # CREATE NEW PROJECT + CHAT
    project_name = req.project_name or "Landing Page Project"
    # 1) Create project
    proj_payload = {"name": project_name}
    proj_res = requests.post("https://api.v0.dev/v1/projects", headers=HEADERS, json=proj_payload)
    if proj_res.status_code != 200:
        raise HTTPException(status_code=500, detail="Project creation failed")
    project = proj_res.json()
    project_id = project["id"]

    # 2) Create chat (initial generation)
    chat_payload = {"projectId": project_id, "message": req.user_prompt, "chatPrivacy": "public"}
    if req.system:
        chat_payload["system"] = req.system
    if model_cfg:
        chat_payload["modelConfiguration"] = model_cfg

    chat_res = requests.post("https://api.v0.dev/v1/chats", headers=HEADERS, json=chat_payload)
    if chat_res.status_code != 200:
        try:
            err = chat_res.json()
        except Exception:
            err = {"error": chat_res.text}
        raise HTTPException(status_code=500, detail={"msg": "Landing page generation failed", "v0": err})

    chat = chat_res.json()
    chat_id = chat["id"]

    # save for later ops (deploy, more prompts, delete)
    save_ids_to_file(project_id, chat_id)

    preview_url = chat["latestVersion"]["demoUrl"]
    files = chat["latestVersion"]["files"]

    return {
        "preview_url": preview_url,
        "files": files,
        "chat_id": chat_id,
        "project_id": project_id,
    }


@app.get("/landing-page/versions")
def list_versions():
    ids = load_ids_from_file()
    if not ids:
        raise HTTPException(status_code=400, detail="No saved project/chat. Create first.")
    chat_id = ids["chat_id"]

    r = requests.get(f"https://api.v0.dev/v1/chats/{chat_id}/versions", headers=HEADERS)
    if r.status_code != 200:
        raise HTTPException(status_code=500, detail="Failed to get versions.")
    data = r.json()
    versions = [
        {
            "id": v["id"],
            "status": v.get("status"),
            "createdAt": v.get("createdAt"),
            "demoUrl": v.get("demoUrl"),
        }
        for v in data.get("data", [])
    ]
    return {"versions": versions}


# --- NEW: Streaming endpoint (SSE) ---

# @app.post(
#     "/landing-page/generate/stream",
#     responses={200: {"content": {"text/event-stream": {}}}},
# )
# def stream_generate(req: GenerateRequest):
#     """
#     Streams tokens from v0 Model API (SSE), then finalizes by calling generate_or_continue
#     to get preview_url + files. SSE events:
#       - event: token   -> incremental text chunks
#       - event: status  -> status updates
#       - event: result  -> final JSON {preview_url, files, chat_id, project_id}
#       - event: error   -> error JSON
#     """
#     # local imports to avoid modifying your global imports
#     import json
#     import requests
#     from typing import Optional
#     from fastapi.responses import StreamingResponse
#
#     MODEL_API_URL = "https://api.v0.dev/v1/chat/completions"
#
#     def sse_format(data: dict | str, event: Optional[str] = None) -> str:
#         """Format a dict or string as an SSE message."""
#         payload = json.dumps(data) if isinstance(data, dict) else str(data)
#         lines = []
#         if event:
#             lines.append(f"event: {event}")
#         for chunk in payload.splitlines():
#             lines.append(f"data: {chunk}")
#         lines.append("")  # blank line terminator
#         return "\n".join(lines) + "\n"
#
#     def event_stream():
#         # 1) Stream from Model API (OpenAI-compatible SSE)
#         messages = []
#         if req.system:
#             messages.append({"role": "system", "content": req.system})
#         messages.append({"role": "user", "content": req.user_prompt})
#
#         model_id = req.model_id or "v0-1.5-md"
#         model_payload = {
#             "model": model_id,
#             "messages": messages,
#             "stream": True,
#         }
#
#         yield sse_format({"message": "starting generation (streaming tokens)..."}, event="status")
#
#         try:
#             with requests.post(
#                     MODEL_API_URL,
#                     headers={**HEADERS, "Content-Type": "application/json"},
#                     json=model_payload,
#                     stream=True,
#                     timeout=600,
#             ) as r:
#                 r.raise_for_status()
#                 buffer = ""
#                 for chunk in r.iter_content(chunk_size=1024, decode_unicode=True):
#                     if not chunk:
#                         continue
#                     buffer += chunk
#                     # Parse SSE lines (each starts with 'data: ')
#                     while True:
#                         nl = buffer.find("\n")
#                         if nl == -1:
#                             break
#                         line = buffer[:nl].strip()
#                         buffer = buffer[nl + 1:]
#                         if not line:
#                             continue
#                         if line.startswith("data: "):
#                             data = line[6:]
#                             if data == "[DONE]":
#                                 yield sse_format({"message": "stream complete"}, event="status")
#                                 raise StopIteration
#
#                             # Try to parse JSON; but be defensive about shape
#                             try:
#                                 obj = json.loads(data)
#                             except json.JSONDecodeError:
#                                 # Non-JSON keepalive/comment — ignore
#                                 continue
#
#                             # If the API returned an error envelope
#                             if isinstance(obj, dict) and obj.get("error"):
#                                 yield sse_format({"error": obj["error"]}, event="error")
#                                 continue
#
#                             # OpenAI-style stream frame: choices may be missing or empty
#                             choices = obj.get("choices") or []
#                             if not choices:
#                                 # Nothing to emit; just continue
#                                 continue
#
#                             delta = choices[0].get("delta") or {}
#
#                             # Sometimes the first delta carries only {"role": "assistant"}; ignore
#                             content = delta.get("content")
#                             if content:
#                                 # This is a token chunk (text)
#                                 yield sse_format(content, event="token")
#         except StopIteration:
#             pass
#         except Exception as e:
#             yield sse_format({"error": f"model stream error: {str(e)}"}, event="error")
#             return
#
#         # 2) Finalize via your existing Platform API flow
#         yield sse_format({"message": "finalizing with Platform API..."}, event="status")
#
#         try:
#             # Reuse your existing function directly (no HTTP hop)
#             result = generate_or_continue(req)  # calls your /landing-page/generate logic
#             yield sse_format(result, event="result")
#         except Exception as e:
#             yield sse_format({"error": f"finalize error: {str(e)}"}, event="error")
#
#     return StreamingResponse(event_stream(), media_type="text/event-stream")


# -------- NEW: Deploy endpoint --------

class DeployRequest(BaseModel):
    project_id: str  # if omitted, will try from landing_page_ids.json
    chat_id: str  # if omitted, will try from landing_page_ids.json
    version_id: Optional[str] = None  # if omitted, we'll use latest chat version


@app.post("/landing-page/deploy")
def deploy_landing_page(req: DeployRequest):
    """
    Deploy a landing page version via v0 Deployments API.

    Resolution order:
      - project_id/chat_id: use req values else fall back to landing_page_ids.json
      - version_id: if missing, fetch latest version from the chat

    Returns the v0 deployment object, including:
      - id, webUrl (public site), inspectorUrl (Vercel dashboard), apiUrl, projectId, chatId, versionId
    """
    # 1) Resolve project_id & chat_id
    project_id = req.project_id
    chat_id = req.chat_id

    if not project_id or not chat_id:
        ids = load_ids_from_file()
        if not ids:
            raise HTTPException(status_code=400, detail="No saved project/chat. Provide IDs or create first.")
        project_id = project_id or ids.get("project_id")
        chat_id = chat_id or ids.get("chat_id")

    if not project_id or not chat_id:
        raise HTTPException(status_code=400, detail="project_id and chat_id are required.")

    # 2) Resolve version_id (use latest if not provided)
    version_id = req.version_id
    if not version_id:
        chat_get = requests.get(f"https://api.v0.dev/v1/chats/{chat_id}", headers=HEADERS)
        if chat_get.status_code != 200:
            try:
                err = chat_get.json()
            except Exception:
                err = {"error": chat_get.text}
            raise HTTPException(status_code=502, detail={"msg": "Failed to fetch chat for latest version", "v0": err})

        chat_obj = chat_get.json()
        latest = chat_obj.get("latestVersion") or {}
        version_id = latest.get("id")
        if not version_id:
            raise HTTPException(status_code=400, detail="Could not resolve a latest version for this chat.")

    # 3) Create deployment
    payload = {
        "projectId": project_id,
        "chatId": chat_id,
        "versionId": version_id,
    }

    resp = requests.post(
        "https://api.v0.dev/v1/deployments",
        headers={**HEADERS, "Content-Type": "application/json"},
        json=payload,
    )

    if resp.status_code != 200:
        try:
            err = resp.json()
        except Exception:
            err = {"error": resp.text}
        raise HTTPException(status_code=502, detail={"msg": "Deployment failed", "v0": err})

    deployment = resp.json()
    # Return the full object so caller gets webUrl + inspectorUrl, etc.
    return deployment
