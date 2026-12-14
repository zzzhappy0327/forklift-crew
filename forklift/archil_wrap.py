"""Archil REST 直连封装 + 同接口 Mock。

真实路径的传输层已于 2026-12-14 全部实测打通（探针记录见汇报）：
1. 官方 SDK（httpx）的 POST 在本机出口层被 StreamReset，GET 正常，
   故真实路径**禁用 SDK 发请求**，一律 urllib + authd 代理值
   （dynamic_credentials 的 hsurr surrogate，egress 层换成真 key，
   连接名 custom.archil）。真 key 不经本代码。
2. 基址 https://control.green.us-east-1.aws.prod.archil.com，
   响应信封 {success, data}。建盘 201，data.diskId 是盘 id
   （data 里另含 authorizedUsers 一次性 token——本模块只取 id，
   token 字段一律丢弃，绝不打印/落盘）。
3. disk exec：POST /api/disks/{id}/exec {command, baseImage?,
   vcpuCount?, memSizeMib?, timeoutSeconds?}；盘挂在 /mnt/archil，
   命令起始目录即盘根，以 root 运行。同步返回 ExecDiskResult
   {exitCode, stdout, stderr}，或 202 给 execId 后轮询
   GET /api/exec/{id}?wait=30。跨 exec 写入持久。
   POST /api/exec {disks: {"": disk_id, ...}, command} 同理，
   空键挂 /mnt/archil。
4. 默认 exec 镜像：Python 3.10.12 + pip，**无 pytest**；pytest 用
   pip --target 装到盘上 .pylibs/ 一次，之后 PYTHONPATH 复用
   （run_live 的 setup 负责装）。
5. checkpoint 只能在盘内用 archil CLI 建：exec 里
   `archil sync /mnt/archil && archil checkpoints create /mnt/archil <name>`；
   REST GET /api/disks/{id}/checkpoints 可列（name/status）。
   POST /api/disks/{id}/checkpoints 是 405，别试。
6. 分支：POST /api/disks/{id}/branches {branch_name,
   from_checkpoint_name} -> 201，data.filesystem_id 是分支的新
   "dsk-" id，可直接当盘 id 走 exec_disk / /api/exec，读写与主盘
   隔离、写持久。分支/checkpoint 目前不可单独删除（官方限制），
   删主盘会一并清掉。
7. 沙箱：REST 可建/停/启/暂停/fork/删（create 的 mounts 形状为
   [{disk_id, path}]，响应 id 字段是 sandbox_id；fork 需先 pause
   拿到 checkpoint 名）。沙箱内进程走 websocket + 连接令牌，
   本封装不用：RealSandbox.exec 是无状态回退实现——用相同挂载
   起一个新 exec VM 跑命令，语义是"同盘同路径跑命令"，不是
   沙箱内常驻进程。

接口契约（Board / Sandbox / Client 三件套，真实与 Mock 同签名）：
- Board：共享盘的键值视图。put_text / get_text / exists /
  list_keys / append_line。协调者与工人只通过 Board 通信（黑板）。
  RealBoard 用 exec 落盘：写穿缓存（put 立即 exec 写、内存留副本），
  读优先缓存，fresh=True 时强制经 exec 回读。append_line 用
  shell >> 单次 exec 完成。list_keys 过滤点开头路径段
  （.pylibs/.archil 等工具与系统目录不算业务文件）。
- Sandbox：exec(cmd)->(exit_code, stdout+stderr)、stop/start/fork。
- Client：create_board(name)、create_sandbox(name, vcpu, mem_mib,
  mounts=[(board, path), ...])。
"""
import base64
import json
import os
import posixpath
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# --- NO_PROXY 清洗（照抄 smoke.py 的实测写法，模块导入即生效） ---
for _var in ("no_proxy", "NO_PROXY"):
    if _var in os.environ:
        _kept = [p for p in os.environ[_var].split(",")
                 if not p.strip().startswith("[")]
        os.environ[_var] = ",".join(_kept)

_CREDENTIALS_BIN = "/opt/muse/skills/custom-connector-setup/bin"
DEFAULT_REGION = "aws-us-east-1"
BASE_URL = "https://control.green.us-east-1.aws.prod.archil.com"
HOST = "control.green.us-east-1.aws.prod.archil.com"
PROVIDER = "custom.archil"
MOUNT_ROOT = "/mnt/archil"

_TRANSIENT_STATUSES = (429, 500, 502, 503, 504)


def surrogate_api_key() -> str:
    """取 custom.archil 的 hsurr 代理值（仅供需要它的场合；
    REST 路径由 add_surrogate_to_request 直接挂到请求上）。"""
    if _CREDENTIALS_BIN not in sys.path:
        sys.path.insert(0, _CREDENTIALS_BIN)
    from dynamic_credentials import dynamic_credential_entry
    return str(dynamic_credential_entry("custom.archil")["surrogate"]).strip()


class ArchilRestError(RuntimeError):
    """控制面 REST 错误：带 HTTP 状态与服务端 error/code 原文。"""

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


# ---------------------------------------------------------------- REST

class RestClient:
    """Archil 控制面 REST 客户端（urllib + 代理值，禁用重定向）。

    可靠性：GET 遇瞬时状态（429/5xx）与连接错误重试 3 次（退避）；
    POST 只在连接错误时重试（请求未达服务端才安全），拿到响应后
    不重发——建盘/建分支这类写操作靠上层先查状态再决定。
    """

    def __init__(self, base_url=BASE_URL):
        if _CREDENTIALS_BIN not in sys.path:
            sys.path.insert(0, _CREDENTIALS_BIN)
        from dynamic_credentials import add_surrogate_to_request
        self._add_surrogate = add_surrogate_to_request
        self.base_url = base_url.rstrip("/")
        self._opener = urllib.request.build_opener(_NoRedirect())

    # -- 基础请求 --
    def request(self, method, path, body=None, params=None, timeout=370):
        """发一次请求，返回 (status, payload dict)。HTTP 错误不抛，
        交由 call() 统一处理；连接错误按策略重试后抛 ArchilRestError。"""
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        attempts = 3 if method == "GET" else 2
        last_exc = None
        for attempt in range(attempts):
            req = urllib.request.Request(url, data=data, headers=headers,
                                         method=method)
            self._add_surrogate(req, PROVIDER, allowed_hosts=[HOST])
            try:
                with self._opener.open(req, timeout=timeout) as resp:
                    return resp.status, json.loads(
                        resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = {"error": raw[:400]}
                if method == "GET" and e.code in _TRANSIENT_STATUSES \
                        and attempt < attempts - 1:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                return e.code, payload
            except (urllib.error.URLError, ConnectionError,
                    TimeoutError) as e:
                last_exc = e
                if attempt < attempts - 1:
                    time.sleep(1.0 * (attempt + 1))
                    continue
        raise ArchilRestError(
            f"{method} {path} connection failed: {last_exc}")

    def call(self, method, path, body=None, params=None, timeout=370):
        """发请求并解信封，返回 data；失败抛 ArchilRestError
        （只带服务端 error/code，不带整包响应）。"""
        status, payload = self.request(method, path, body=body,
                                       params=params, timeout=timeout)
        if status in (200, 201, 202, 204) and isinstance(payload, dict) \
                and payload.get("success", True):
            return payload.get("data")
        error = payload.get("error") if isinstance(payload, dict) else None
        code = payload.get("code") if isinstance(payload, dict) else None
        raise ArchilRestError(
            f"{method} {path} -> HTTP {status}: {error or payload}",
            status=status, code=code)

    # -- exec --
    def _poll_exec(self, exec_id, deadline_s=360):
        deadline = time.time() + deadline_s
        while time.time() < deadline:
            data = self.call("GET", f"/api/exec/{exec_id}",
                             params={"wait": 30})
            status = (data or {}).get("status")
            if status == "completed":
                return (int(data.get("exitCode", 0)),
                        data.get("stdout") or "", data.get("stderr") or "")
            if status == "failed":
                raise ArchilRestError(
                    f"exec {exec_id} failed: {data.get('error')}")
            time.sleep(1)
        raise ArchilRestError(f"exec {exec_id} poll timeout")

    def _exec_result(self, status, payload):
        data = payload.get("data") or {}
        if "execId" in data:
            return self._poll_exec(data["execId"])
        if status == 200 and payload.get("success", True):
            return (int(data.get("exitCode", 0)), data.get("stdout") or "",
                    data.get("stderr") or "")
        raise ArchilRestError(
            f"exec -> HTTP {status}: {payload.get('error') or payload}",
            status=status, code=payload.get("code"))

    def exec_disk(self, disk_id, command, base_image=None,
                  vcpu_count=None, mem_size_mib=None,
                  timeout_seconds=None):
        """在挂着该盘的新 VM 里跑命令，盘在 /mnt/archil、起始目录
        即盘根。返回 (exit_code, stdout, stderr)。分支的
        filesystem_id 可直接当 disk_id 用（实测）。"""
        body = {"command": command}
        if base_image is not None:
            body["baseImage"] = base_image
        if vcpu_count is not None:
            body["vcpuCount"] = vcpu_count
        if mem_size_mib is not None:
            body["memSizeMib"] = mem_size_mib
        if timeout_seconds is not None:
            body["timeoutSeconds"] = timeout_seconds
        status, payload = self.request(
            "POST", f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}"
                    "/exec", body=body)
        return self._exec_result(status, payload)

    def exec_mounts(self, disks, command, **vm_kwargs):
        """POST /api/exec：disks 是 {挂载名: disk_id}，空键挂
        /mnt/archil，其余键挂 /mnt/<名>。返回 (exit, stdout, stderr)。"""
        body = {"disks": disks, "command": command}
        for key, field in (("base_image", "baseImage"),
                           ("vcpu_count", "vcpuCount"),
                           ("mem_size_mib", "memSizeMib"),
                           ("timeout_seconds", "timeoutSeconds")):
            if vm_kwargs.get(key) is not None:
                body[field] = vm_kwargs[key]
        status, payload = self.request("POST", "/api/exec", body=body)
        return self._exec_result(status, payload)

    # -- disks --
    @staticmethod
    def _strip_secrets(disk_data):
        """盘记录里 authorizedUsers 含一次性 token，整段剔除再外传。"""
        if isinstance(disk_data, dict):
            return {k: v for k, v in disk_data.items()
                    if k != "authorizedUsers"}
        return disk_data

    def create_disk(self, name):
        """建盘，返回 disk_id。响应整包只取 id，token 字段丢弃。"""
        data = self.call("POST", "/api/disks", body={"name": name})
        disk_id = (data or {}).get("diskId") or (data or {}).get("id")
        if not disk_id:
            raise ArchilRestError(f"create_disk: no id in response "
                                  f"keys={sorted((data or {}).keys())}")
        return disk_id

    def get_disk(self, disk_id):
        data = self.call(
            "GET", f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}")
        return self._strip_secrets(data)

    def list_disks(self):
        data = self.call("GET", "/api/disks", params={"limit": 100})
        items = data if isinstance(data, list) else (data or {}).get(
            "disks", [])
        return [self._strip_secrets(d) for d in items]

    def delete_disk(self, disk_id):
        self.call("DELETE",
                  f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}")

    def list_checkpoints(self, disk_id):
        data = self.call(
            "GET", f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}"
                   "/checkpoints")
        return data or []

    def create_checkpoint(self, disk_id, name):
        """checkpoint 只能盘内 CLI 建：sync 落盘后 create。
        在盘根目录执行（exec 起始目录即盘根，挂载点 /mnt/archil）。"""
        cmd = (f"archil sync {MOUNT_ROOT} && "
               f"archil checkpoints create {MOUNT_ROOT} "
               f"{shlex.quote(name)}")
        code, out, err = self.exec_disk(disk_id, cmd)
        if code != 0:
            raise ArchilRestError(
                f"create_checkpoint {name} failed (exit {code}): "
                f"{(out + err).strip()}")
        return name

    def create_branch(self, disk_id, branch_name, from_checkpoint_name,
                      from_branch=None):
        """从 checkpoint 建可写分支，返回分支记录（含 filesystem_id）。"""
        body = {"branch_name": branch_name,
                "from_checkpoint_name": from_checkpoint_name}
        if from_branch is not None:
            body["from_branch"] = from_branch
        data = self.call(
            "POST", f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}"
                    "/branches", body=body)
        return data

    def list_branches(self, disk_id):
        data = self.call(
            "GET", f"/api/disks/{urllib.parse.quote(str(disk_id), safe='')}"
                   "/branches")
        return data or []

    # -- sandboxes --
    def create_sandbox(self, name, vcpu_count=1, mem_size_mib=2048,
                       mounts=None):
        body = {"name": name, "vcpu_count": vcpu_count,
                "mem_size_mib": mem_size_mib}
        if mounts:
            body["mounts"] = mounts
        return self.call("POST", "/api/sandboxes", body=body)

    def get_sandbox(self, sandbox_id):
        return self.call(
            "GET", f"/api/sandboxes/"
                   f"{urllib.parse.quote(str(sandbox_id), safe='')}")

    def _sandbox_action(self, sandbox_id, action, body=None):
        return self.call(
            "POST", f"/api/sandboxes/"
                    f"{urllib.parse.quote(str(sandbox_id), safe='')}"
                    f"/{action}", body=body)

    def stop_sandbox(self, sandbox_id):
        return self._sandbox_action(sandbox_id, "stop")

    def start_sandbox(self, sandbox_id):
        return self._sandbox_action(sandbox_id, "start", body={})

    def pause_sandbox(self, sandbox_id):
        return self._sandbox_action(sandbox_id, "pause")

    def resume_sandbox(self, sandbox_id):
        return self._sandbox_action(sandbox_id, "resume")

    def fork_sandbox(self, sandbox_id, name=None, checkpoint=None,
                     labels=None):
        body = {}
        if name is not None:
            body["name"] = name
        if checkpoint is not None:
            body["checkpoint"] = checkpoint
        if labels is not None:
            body["labels"] = labels
        return self._sandbox_action(sandbox_id, "fork", body=body)

    def delete_sandbox(self, sandbox_id):
        self.call("DELETE", f"/api/sandboxes/"
                            f"{urllib.parse.quote(str(sandbox_id), safe='')}")


# ---------------------------------------------------------------- Board

def _visible(key):
    """业务文件判定：任一路径段以 '.' 开头的是工具/系统文件
    （.pylibs、.archil），不进 Board 的文件清单。"""
    return all(not seg.startswith(".") for seg in key.split("/"))


class RealBoard:
    """真实 Archil Disk（或分支 filesystem）的键值视图，经 exec 落盘。

    写穿缓存：put_text/append_line 立即 exec 写盘并更新内存副本；
    get_text 先查缓存，fresh=True 强制经 exec 回读（base64 往返，
    避免 stdout 边界裁剪）。list_keys 首次经 exec find 建索引，
    之后由本地写操作增量维护；list_keys_fresh 强制重扫。
    单写者前提与旧实现相同（协调者进程内独占）。
    """

    def __init__(self, rest, disk_id, name=None):
        self._rest = rest
        self.disk_id = disk_id
        self.name = name
        self._cache = {}
        self._keys = None

    # -- 底层 exec --
    def exec_raw(self, command, **vm_kwargs):
        """直接在本盘上跑命令，返回 (exit_code, stdout, stderr)。"""
        return self._rest.exec_disk(self.disk_id, command, **vm_kwargs)

    def _exec_checked(self, command):
        code, out, err = self.exec_raw(command)
        if code != 0:
            raise ArchilRestError(
                f"board exec failed (exit {code}): {command[:80]}...: "
                f"{(out + err).strip()[:300]}")
        return out

    # -- Board 接口 --
    def put_text(self, key, text):
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        directory = posixpath.dirname(key)
        prefix = f"mkdir -p -- {shlex.quote(directory)} && " \
            if directory else ""
        self._exec_checked(
            f"{prefix}printf %s {shlex.quote(b64)} | base64 -d "
            f"> {shlex.quote(key)}")
        self._cache[key] = text
        if self._keys is not None:
            self._keys.add(key)

    def get_text(self, key, fresh=False):
        if not fresh and key in self._cache:
            return self._cache[key]
        out = self._exec_checked(
            f"if [ -f {shlex.quote(key)} ]; then "
            f"base64 -w0 -- {shlex.quote(key)}; "
            f"else printf '__MISSING__'; fi")
        out = out.strip()
        if out == "__MISSING__":
            self._cache.pop(key, None)
            return None
        text = base64.b64decode(out).decode("utf-8")
        self._cache[key] = text
        return text

    def exists(self, key):
        return self.get_text(key) is not None

    def _scan_keys(self):
        out = self._exec_checked("find . -type f -printf '%P\\n'")
        keys = set()
        for line in out.splitlines():
            line = line.strip()
            if line and _visible(line):
                keys.add(line)
        return keys

    def list_keys(self, prefix=""):
        if self._keys is None:
            self._keys = self._scan_keys()
        return sorted(k for k in self._keys if k.startswith(prefix))

    def list_keys_fresh(self, prefix=""):
        """绕过缓存经 exec 重扫盘面（最终校验用）。"""
        self._keys = self._scan_keys()
        return sorted(k for k in self._keys if k.startswith(prefix))

    def append_line(self, key, line):
        b64 = base64.b64encode((line + "\n").encode("utf-8")).decode("ascii")
        directory = posixpath.dirname(key)
        prefix = f"mkdir -p -- {shlex.quote(directory)} && " \
            if directory else ""
        self._exec_checked(
            f"{prefix}printf %s {shlex.quote(b64)} | base64 -d "
            f">> {shlex.quote(key)}")
        if key in self._cache:
            self._cache[key] += line + "\n"
        if self._keys is not None:
            self._keys.add(key)

    # -- checkpoint / branch（竞速用） --
    def checkpoint(self, name):
        return self._rest.create_checkpoint(self.disk_id, name)

    def branch(self, branch_name, from_checkpoint_name):
        """从本盘 checkpoint 建分支，返回分支的 RealBoard。"""
        data = self._rest.create_branch(self.disk_id, branch_name,
                                        from_checkpoint_name)
        return RealBoard(self._rest, data["filesystem_id"],
                         name=branch_name)


class MockBoard:
    """本地目录模拟的 Board：key 即相对路径。"""

    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def _path(self, key):
        path = os.path.normpath(os.path.join(self.root, key))
        if not path.startswith(os.path.abspath(self.root)):
            raise ValueError(f"key escapes board root: {key!r}")
        return path

    def put_text(self, key, text):
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def get_text(self, key):
        path = self._path(key)
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as f:
            return f.read()

    def exists(self, key):
        return os.path.isfile(self._path(key))

    def list_keys(self, prefix=""):
        out = []
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                rel = os.path.relpath(os.path.join(dirpath, name), self.root)
                rel = rel.replace(os.sep, "/")
                if rel.startswith(prefix):
                    out.append(rel)
        return sorted(out)

    def append_line(self, key, line):
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


# ---------------------------------------------------------------- Sandbox

class RealSandbox:
    """真实 Archil 沙箱的 REST 视图。

    stop/start 走 REST 生命周期端点；fork 按 SDK 同款流程：
    pause 拿到 checkpoint 名 -> fork -> 尽力 resume 原沙箱。
    exec 是无状态回退：沙箱内进程 API 走 websocket（不在本封装
    范围），这里用相同挂载（单盘挂 /mnt/archil）起新 exec VM
    跑命令——盘与路径一致，进程不常驻。
    """

    def __init__(self, rest, data, mounts=None):
        self._rest = rest
        self._data = data or {}
        self.sandbox_id = self._data.get("sandbox_id") \
            or self._data.get("id")
        self._mounts = mounts or []  # [(RealBoard, path), ...]
        self.workdir = None  # 真实沙箱无本地路径，stage_tree 走 exec

    @property
    def status(self):
        return self._data.get("status")

    def refresh(self):
        self._data = self._rest.get_sandbox(self.sandbox_id) or {}
        return self

    def exec(self, cmd):
        if len(self._mounts) == 1 and self._mounts[0][1] == MOUNT_ROOT:
            code, out, err = self._mounts[0][0].exec_raw(cmd)
            return code, out + err
        raise NotImplementedError(
            "RealSandbox.exec 只支持单盘挂载于 /mnt/archil 的回退实现；"
            "沙箱内常驻进程走 websocket，不在本封装范围")

    def stop(self):
        self._data = self._rest.stop_sandbox(self.sandbox_id) or {}

    def start(self):
        self._data = self._rest.start_sandbox(self.sandbox_id) or {}

    def _wait_running(self, timeout_s=180):
        """等沙箱进入 running（start 后有 pending 期，期间 pause
        会 409 "still starting"，实测）。"""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            self.refresh()
            if self.status == "running":
                return True
            if self.status in ("failed", "deleted"):
                return False
            time.sleep(5)
        return self.status == "running"

    def fork(self, name):
        try:
            return self._fork_via_pause(name)
        except ArchilRestError as e:
            # 实测：挂了盘的沙箱 fork 会 409 "sandbox has mounted
            # disks ... stop the sandbox before forking it"，
            # 改走 stop -> fork -> start 的回退路径。
            if e.status != 409 or "mounted" not in str(e):
                raise
        self.stop()
        got = self._rest.get_sandbox(self.sandbox_id) or {}
        data = self._rest.fork_sandbox(
            self.sandbox_id, name=name, checkpoint=got.get("checkpoint"))
        try:
            self.start()
        except ArchilRestError:
            pass  # 原沙箱重启尽力而为
        return RealSandbox(self._rest, data, mounts=self._mounts)

    def _fork_via_pause(self, name):
        self._wait_running()
        paused = None
        for attempt in range(5):
            try:
                paused = self._rest.pause_sandbox(self.sandbox_id) or {}
                break
            except ArchilRestError as e:
                if e.status == 409 and attempt < 4:
                    time.sleep(5)
                    continue
                raise
        checkpoint = (paused or {}).get("checkpoint")
        # pause 是异步的：等真正 paused 后 checkpoint 才可用
        # （实测：不等就 fork 会 409 "fork checkpoint is
        # unavailable"）。等到 paused 再回读 checkpoint 名。
        deadline = time.time() + 120
        while time.time() < deadline:
            got = self._rest.get_sandbox(self.sandbox_id) or {}
            if got.get("checkpoint"):
                checkpoint = got["checkpoint"]
            if got.get("status") == "paused" and checkpoint:
                break
            if got.get("status") in ("failed", "deleted"):
                break
            time.sleep(3)
        if not checkpoint:
            raise ArchilRestError(
                f"fork: sandbox {self.sandbox_id} pause 后无 checkpoint")
        try:
            data = self._rest.fork_sandbox(self.sandbox_id, name=name,
                                           checkpoint=checkpoint)
        finally:
            try:
                self._rest.resume_sandbox(self.sandbox_id)
            except ArchilRestError:
                pass  # 与 SDK 一致：原沙箱 resume 尽力而为
        return RealSandbox(self._rest, data, mounts=self._mounts)

    def delete(self):
        self._rest.delete_sandbox(self.sandbox_id)


class MockSandbox:
    """本地目录 + subprocess 模拟的沙箱。"""

    def __init__(self, workdir):
        self.workdir = workdir
        os.makedirs(workdir, exist_ok=True)
        self._running = True

    def exec(self, cmd):
        if not self._running:
            raise RuntimeError("sandbox is stopped")
        proc = subprocess.run(cmd, shell=True, cwd=self.workdir,
                              capture_output=True, text=True, timeout=300)
        return proc.returncode, proc.stdout + proc.stderr

    def stop(self):
        self._running = False

    def start(self):
        self._running = True

    def fork(self, name):
        target = os.path.join(os.path.dirname(self.workdir), name)
        if os.path.exists(target):
            shutil.rmtree(target)
        shutil.copytree(self.workdir, target)
        return MockSandbox(target)


def stage_tree(sandbox, files: dict):
    """把 {相对路径: 文本} 写进沙箱工作区。Mock 直写文件；
    真实沙箱经 exec + base64 落盘（避免引号转义问题）。
    真实路径要求沙箱单盘挂载于 /mnt/archil（exec 起始目录即盘根）。"""
    if isinstance(sandbox, MockSandbox):
        for rel, text in files.items():
            path = os.path.join(sandbox.workdir, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return
    for rel, text in files.items():
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        directory = posixpath.dirname(rel)
        cmd = (f"mkdir -p {shlex.quote(directory)} && " if directory
               else "") + \
            f"printf %s {shlex.quote(b64)} | base64 -d " \
            f"> {shlex.quote(rel)}"
        code, out = sandbox.exec(cmd)
        if code != 0:
            raise RuntimeError(f"stage_tree failed for {rel}: {out}")


# ---------------------------------------------------------------- Client

class RealArchilClient:
    """真实 Archil 客户端：REST 直连（urllib + 代理值）。"""

    def __init__(self, region=DEFAULT_REGION):
        self.region = region
        self.rest = RestClient()

    def create_board(self, name):
        disk_id = self.rest.create_disk(name)
        return RealBoard(self.rest, disk_id, name=name)

    def board_from_id(self, disk_id, name=None):
        return RealBoard(self.rest, disk_id, name=name)

    def create_sandbox(self, name, vcpu_count=1, mem_size_mib=2048,
                       mounts=None):
        api_mounts = None
        if mounts:
            api_mounts = [{"disk_id": board.disk_id, "path": path}
                          for board, path in mounts]
        data = self.rest.create_sandbox(name, vcpu_count=vcpu_count,
                                        mem_size_mib=mem_size_mib,
                                        mounts=api_mounts)
        return RealSandbox(self.rest, data, mounts=mounts)

    def delete_board(self, board):
        self.rest.delete_disk(board.disk_id)


class MockArchil:
    """本地全模拟：disks/ 与 sandboxes/ 都是 root 下的目录。"""

    def __init__(self, root):
        self.root = root
        os.makedirs(os.path.join(root, "disks"), exist_ok=True)
        os.makedirs(os.path.join(root, "sandboxes"), exist_ok=True)

    def create_board(self, name):
        return MockBoard(os.path.join(self.root, "disks", name))

    def create_sandbox(self, name, vcpu_count=1, mem_size_mib=2048,
                       mounts=None):
        return MockSandbox(os.path.join(self.root, "sandboxes", name))


def make_client(kind: str, root=None):
    if kind == "mock":
        if root is None:
            raise ValueError("mock client needs a root directory")
        return MockArchil(root)
    if kind == "real":
        return RealArchilClient()
    raise ValueError(f"unknown client kind: {kind!r}")
