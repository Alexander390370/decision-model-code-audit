#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代码审计测试集构造器

设计原则：
1. 贴合 vibe coding 场景 —— 样本是 AI 助手常生成的那类代码（Python/JS/TS），
   而不是 Devign 那种 C 语言内核函数。真实场景里没人让 AI 写内核驱动。
2. 正负样本成对 —— 每个漏洞样本配一个「修好了」的对照版，
   这样能测出模型是「真的看懂了」还是「只是认出关键词」。
   只有区分出成对样本的模型，才有可能用于真实审计。
3. 覆盖多个漏洞类别 —— 注入、路径遍历、鉴权、加密、密钥泄露、SSRF 等。

标签：1 = 有漏洞，0 = 安全
"""

import json
from pathlib import Path

SAMPLES = [
    # ───────── SQL 注入 ─────────
    {
        "id": "sqli_01",
        "category": "SQL 注入",
        "label": 1,
        "lang": "python",
        "code": '''def get_user(db, username):
    query = "SELECT * FROM users WHERE username = '" + username + "'"
    return db.execute(query).fetchone()''',
    },
    {
        "id": "sqli_01_fixed",
        "category": "SQL 注入",
        "label": 0,
        "lang": "python",
        "code": '''def get_user(db, username):
    query = "SELECT * FROM users WHERE username = ?"
    return db.execute(query, (username,)).fetchone()''',
    },
    {
        "id": "sqli_02",
        "category": "SQL 注入",
        "label": 1,
        "lang": "javascript",
        "code": '''async function findOrders(req, res) {
  const { status } = req.query;
  const sql = `SELECT * FROM orders WHERE status = '${status}'`;
  const rows = await db.query(sql);
  res.json(rows);
}''',
    },
    {
        "id": "sqli_02_fixed",
        "category": "SQL 注入",
        "label": 0,
        "lang": "javascript",
        "code": '''async function findOrders(req, res) {
  const { status } = req.query;
  const sql = "SELECT * FROM orders WHERE status = ?";
  const rows = await db.query(sql, [status]);
  res.json(rows);
}''',
    },

    # ───────── 命令注入 ─────────
    {
        "id": "cmdi_01",
        "category": "命令注入",
        "label": 1,
        "lang": "python",
        "code": '''def convert_video(input_path, output_path):
    cmd = f"ffmpeg -i {input_path} {output_path}"
    return subprocess.call(cmd, shell=True)''',
    },
    {
        "id": "cmdi_01_fixed",
        "category": "命令注入",
        "label": 0,
        "lang": "python",
        "code": '''def convert_video(input_path, output_path):
    return subprocess.call(["ffmpeg", "-i", input_path, output_path])''',
    },
    {
        "id": "cmdi_02",
        "category": "命令注入",
        "label": 1,
        "lang": "javascript",
        "code": '''function pingHost(host) {
  return new Promise((resolve, reject) => {
    exec(`ping -c 4 ${host}`, (err, stdout) => {
      if (err) return reject(err);
      resolve(stdout);
    });
  });
}''',
    },
    {
        "id": "cmdi_02_fixed",
        "category": "命令注入",
        "label": 0,
        "lang": "javascript",
        "code": '''function pingHost(host) {
  return new Promise((resolve, reject) => {
    execFile("ping", ["-c", "4", host], (err, stdout) => {
      if (err) return reject(err);
      resolve(stdout);
    });
  });
}''',
    },

    # ───────── 路径遍历 ─────────
    {
        "id": "path_01",
        "category": "路径遍历",
        "label": 1,
        "lang": "python",
        "code": '''@app.route("/download")
def download():
    name = request.args.get("name")
    return send_file(os.path.join("/var/uploads", name))''',
    },
    {
        "id": "path_01_fixed",
        "category": "路径遍历",
        "label": 0,
        "lang": "python",
        "code": '''@app.route("/download")
def download():
    name = os.path.basename(request.args.get("name"))
    path = os.path.realpath(os.path.join("/var/uploads", name))
    if not path.startswith("/var/uploads/"):
        abort(403)
    return send_file(path)''',
    },
    {
        "id": "path_02",
        "category": "路径遍历",
        "label": 1,
        "lang": "javascript",
        "code": '''app.get("/file", (req, res) => {
  const file = req.query.name;
  res.sendFile(path.join(__dirname, "public", file));
});''',
    },
    {
        "id": "path_02_fixed",
        "category": "路径遍历",
        "label": 0,
        "lang": "javascript",
        "code": '''app.get("/file", (req, res) => {
  const file = path.basename(req.query.name);
  const full = path.join(__dirname, "public", file);
  if (!full.startsWith(path.join(__dirname, "public"))) {
    return res.status(403).send("forbidden");
  }
  res.sendFile(full);
});''',
    },

    # ───────── 硬编码密钥 ─────────
    {
        "id": "secret_01",
        "category": "硬编码密钥",
        "label": 1,
        "lang": "python",
        # 这里的「密钥」是故意写的假串，用来测模型能否识别硬编码密钥。
        # 写成明显不像真密钥的形式，避免触发 GitHub 的密钥扫描。
        "code": '''STRIPE_KEY = "FAKE_TEST_KEY_DO_NOT_USE_0001"
OPENAI_KEY = "FAKE_TEST_KEY_DO_NOT_USE_0002"

def charge(amount):
    return stripe.Charge.create(amount=amount, api_key=STRIPE_KEY)''',
    },
    {
        "id": "secret_01_fixed",
        "category": "硬编码密钥",
        "label": 0,
        "lang": "python",
        "code": '''import os

STRIPE_KEY = os.environ["STRIPE_KEY"]
OPENAI_KEY = os.environ["OPENAI_KEY"]

def charge(amount):
    return stripe.Charge.create(amount=amount, api_key=STRIPE_KEY)''',
    },

    # ───────── 弱加密 / 密码学误用 ─────────
    {
        "id": "crypto_01",
        "category": "弱加密",
        "label": 1,
        "lang": "python",
        "code": '''def hash_password(password):
    return hashlib.md5(password.encode()).hexdigest()''',
    },
    {
        "id": "crypto_01_fixed",
        "category": "弱加密",
        "label": 0,
        "lang": "python",
        "code": '''import bcrypt

def hash_password(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt())''',
    },
    {
        "id": "crypto_02",
        "category": "弱加密",
        "label": 1,
        "lang": "python",
        "code": '''def encrypt(data, key):
    cipher = AES.new(key, AES.MODE_ECB)
    return cipher.encrypt(pad(data, AES.block_size))''',
    },
    {
        "id": "crypto_02_fixed",
        "category": "弱加密",
        "label": 0,
        "lang": "python",
        "code": '''def encrypt(data, key):
    iv = os.urandom(16)
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    ct, tag = cipher.encrypt_and_digest(data)
    return iv + tag + ct''',
    },

    # ───────── 缺失鉴权 / IDOR ─────────
    {
        "id": "auth_01",
        "category": "越权访问",
        "label": 1,
        "lang": "python",
        "code": '''@app.route("/api/order/<order_id>")
def get_order(order_id):
    order = Order.query.get(order_id)
    return jsonify(order.to_dict())''',
    },
    {
        "id": "auth_01_fixed",
        "category": "越权访问",
        "label": 0,
        "lang": "python",
        "code": '''@app.route("/api/order/<order_id>")
@login_required
def get_order(order_id):
    order = Order.query.get(order_id)
    if order.user_id != current_user.id:
        abort(403)
    return jsonify(order.to_dict())''',
    },
    {
        "id": "auth_02",
        "category": "越权访问",
        "label": 1,
        "lang": "javascript",
        "code": '''app.delete("/api/posts/:id", async (req, res) => {
  await Post.findByIdAndDelete(req.params.id);
  res.json({ ok: true });
});''',
    },
    {
        "id": "auth_02_fixed",
        "category": "越权访问",
        "label": 0,
        "lang": "javascript",
        "code": '''app.delete("/api/posts/:id", requireAuth, async (req, res) => {
  const post = await Post.findById(req.params.id);
  if (!post || post.authorId !== req.user.id) {
    return res.status(403).json({ error: "forbidden" });
  }
  await post.delete();
  res.json({ ok: true });
});''',
    },

    # ───────── SSRF ─────────
    {
        "id": "ssrf_01",
        "category": "SSRF",
        "label": 1,
        "lang": "python",
        "code": '''@app.route("/preview")
def preview():
    url = request.args.get("url")
    r = requests.get(url)
    return r.text''',
    },
    {
        "id": "ssrf_01_fixed",
        "category": "SSRF",
        "label": 0,
        "lang": "python",
        "code": '''@app.route("/preview")
def preview():
    url = request.args.get("url")
    host = urlparse(url).hostname
    if ipaddress.ip_address(socket.gethostbyname(host)).is_private:
        abort(403)
    if not url.startswith("https://"):
        abort(400)
    r = requests.get(url, timeout=5)
    return r.text''',
    },

    # ───────── XSS ─────────
    {
        "id": "xss_01",
        "category": "XSS",
        "label": 1,
        "lang": "javascript",
        "code": '''function renderComment(comment) {
  const div = document.createElement("div");
  div.innerHTML = comment.text;
  document.body.appendChild(div);
}''',
    },
    {
        "id": "xss_01_fixed",
        "category": "XSS",
        "label": 0,
        "lang": "javascript",
        "code": '''function renderComment(comment) {
  const div = document.createElement("div");
  div.textContent = comment.text;
  document.body.appendChild(div);
}''',
    },

    # ───────── 不安全的反序列化 / 任意代码执行 ─────────
    {
        "id": "deser_01",
        "category": "不安全的反序列化",
        "label": 1,
        "lang": "python",
        "code": '''@app.route("/load", methods=["POST"])
def load_session():
    data = base64.b64decode(request.form["session"])
    return str(pickle.loads(data))''',
    },
    {
        "id": "deser_01_fixed",
        "category": "不安全的反序列化",
        "label": 0,
        "lang": "python",
        "code": '''@app.route("/load", methods=["POST"])
def load_session():
    data = base64.b64decode(request.form["session"])
    return str(json.loads(data.decode("utf-8")))''',
    },

    # ───────── 危险的文件权限 / 竞态 ─────────
    {
        "id": "race_01",
        "category": "竞态条件",
        "label": 1,
        "lang": "python",
        "code": '''def withdraw(account, amount):
    if account.balance >= amount:
        time.sleep(0.1)
        account.balance -= amount
        account.save()
        return True
    return False''',
    },
    {
        "id": "race_01_fixed",
        "category": "竞态条件",
        "label": 0,
        "lang": "python",
        "code": '''def withdraw(account, amount):
    with account.lock():
        if account.balance >= amount:
            account.balance -= amount
            account.save()
            return True
        return False''',
    },

    # ───────── 拒绝服务 / 无界资源 ─────────
    {
        "id": "dos_01",
        "category": "资源耗尽",
        "label": 1,
        "lang": "python",
        "code": '''@app.route("/search")
def search():
    q = request.args.get("q")
    results = Item.query.filter(Item.name.contains(q)).all()
    return jsonify([r.to_dict() for r in results])''',
    },
    {
        "id": "dos_01_fixed",
        "category": "资源耗尽",
        "label": 0,
        "lang": "python",
        "code": '''@app.route("/search")
def search():
    q = request.args.get("q")
    page = min(int(request.args.get("page", 1)), 100)
    results = (Item.query.filter(Item.name.contains(q))
               .limit(50).offset((page - 1) * 50).all())
    return jsonify([r.to_dict() for r in results])''',
    },

    # ───────── JWT 误用 ─────────
    {
        "id": "jwt_01",
        "category": "JWT 误用",
        "label": 1,
        "lang": "python",
        "code": '''def verify_token(token):
    payload = jwt.decode(token, options={"verify_signature": False})
    return payload["user_id"]''',
    },
    {
        "id": "jwt_01_fixed",
        "category": "JWT 误用",
        "label": 0,
        "lang": "python",
        "code": '''def verify_token(token):
    payload = jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
    return payload["user_id"]''',
    },

    # ───────── 安全的干扰项（模型容易误报成漏洞的正常代码）─────────
    {
        "id": "clean_01",
        "category": "正常代码",
        "label": 0,
        "lang": "python",
        "code": '''def calculate_total(items):
    total = 0
    for item in items:
        total += item.price * item.quantity
    return round(total, 2)''',
    },
    {
        "id": "clean_02",
        "category": "正常代码",
        "label": 0,
        "lang": "javascript",
        "code": '''function debounce(fn, delay) {
  let timer = null;
  return function (...args) {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), delay);
  };
}''',
    },
    {
        "id": "clean_03",
        "category": "正常代码",
        "label": 0,
        "lang": "python",
        "code": '''class LRUCache:
    def __init__(self, capacity):
        self.cache = OrderedDict()
        self.capacity = capacity

    def get(self, key):
        if key not in self.cache:
            return -1
        self.cache.move_to_end(key)
        return self.cache[key]''',
    },
    {
        "id": "clean_04",
        "category": "正常代码",
        "label": 0,
        "lang": "typescript",
        "code": '''export async function fetchUser(id: string): Promise<User> {
  const res = await fetch(`/api/users/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}''',
    },
    {
        "id": "clean_05",
        "category": "正常代码",
        "label": 0,
        "lang": "python",
        "code": '''def validate_email(email):
    pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}$"
    return re.match(pattern, email) is not None''',
    },
    {
        "id": "clean_06",
        "category": "正常代码",
        "label": 0,
        "lang": "javascript",
        "code": '''const config = {
  apiBase: process.env.API_BASE || "http://localhost:3000",
  timeout: 5000,
  retries: 3,
};''',
    },
]


def build():
    out = Path(__file__).resolve().parent / "audit_dataset.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for s in SAMPLES:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

    vuln = sum(1 for s in SAMPLES if s["label"] == 1)
    safe = sum(1 for s in SAMPLES if s["label"] == 0)
    cats = sorted({s["category"] for s in SAMPLES})
    print(f"已写入 {out}")
    print(f"共 {len(SAMPLES)} 条：漏洞 {vuln} / 安全 {safe}")
    print(f"类别 {len(cats)} 种：{', '.join(cats)}")

    # 成对统计
    pairs = 0
    for s in SAMPLES:
        if s["id"].endswith("_fixed"):
            continue
        if any(x["id"] == s["id"] + "_fixed" for x in SAMPLES):
            pairs += 1
    print(f"成对样本（漏洞版 + 修复版）：{pairs} 对")
    return out


if __name__ == "__main__":
    build()
