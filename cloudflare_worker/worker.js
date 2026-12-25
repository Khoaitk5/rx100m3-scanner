/**
 * Cloudflare Worker (100% Free Serverless) cho Discord Slash Commands:
 *   /help, /start, /stop, /status
 *
 * Kết nối trực tiếp Discord Interactions -> GitHub Actions API
 * giúp bạn gõ /start, /stop, /help ngay trên Discord mà vẫn KHÔNG cần VPS hay mở máy tính!
 *
 * Biến môi trường cần cấu hình trong Cloudflare Worker Secrets:
 *   - DISCORD_PUBLIC_KEY : Public Key trong Discord Developer Portal -> General Information
 *   - GITHUB_TOKEN       : Fine-grained PAT (quyền Actions: Read & Write, Variables: Read & Write)
 *   - GITHUB_OWNER       : Username GitHub của bạn
 *   - GITHUB_REPO        : Tên repo GitHub (ví dụ: rx100m3-scanner)
 *   - GITHUB_WORKFLOW    : Tên file workflow (mặc định: scan.yml)
 *   - GITHUB_REF         : Nhánh git (mặc định: main)
 */

function hexToUint8Array(hex) {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < hex.length; i += 2) {
    bytes[i / 2] = parseInt(hex.slice(i, i + 2), 16);
  }
  return bytes;
}

async function verifyDiscordSignature(request, bodyText, publicKeyHex) {
  const signature = request.headers.get("X-Signature-Ed25519");
  const timestamp = request.headers.get("X-Signature-Timestamp");
  if (!signature || !timestamp || !publicKeyHex) return false;

  const keyBytes = hexToUint8Array(publicKeyHex.trim());
  const sigBytes = hexToUint8Array(signature.trim());
  const message = new TextEncoder().encode(timestamp + bodyText);

  const algorithms = [
    { name: "Ed25519" },
    { name: "NODE-ED25519", namedCurve: "NODE-ED25519" },
  ];

  for (const algo of algorithms) {
    try {
      const key = await crypto.subtle.importKey("raw", keyBytes, algo, false, [
        "verify",
      ]);
      return await crypto.subtle.verify(algo, key, sigBytes, message);
    } catch {
      // Try next WebCrypto Ed25519 algorithm identifier
    }
  }
  return false;
}

async function githubRequest(env, path, method = "GET", body = null) {
  const url = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}${path}`;
  const res = await fetch(url, {
    method,
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "rx100m3-discord-worker",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  return res;
}

async function setScannerEnabled(env, enabled) {
  const value = enabled ? "true" : "false";
  // Try updating existing variable first; create if it doesn't exist (404)
  const patchRes = await githubRequest(
    env,
    "/actions/variables/SCANNER_ENABLED",
    "PATCH",
    { name: "SCANNER_ENABLED", value }
  );
  if (patchRes.ok || patchRes.status === 204) return true;
  if (patchRes.status === 404) {
    const postRes = await githubRequest(env, "/actions/variables", "POST", {
      name: "SCANNER_ENABLED",
      value,
    });
    return postRes.ok || postRes.status === 201;
  }
  return false;
}

async function getScannerEnabled(env) {
  const res = await githubRequest(env, "/actions/variables/SCANNER_ENABLED");
  if (res.status === 404) return true; // default enabled
  if (!res.ok) return null;
  const data = await res.json();
  return String(data.value).toLowerCase() !== "false";
}

async function triggerWorkflowDispatch(env) {
  const workflow = env.GITHUB_WORKFLOW || "scan.yml";
  const ref = env.GITHUB_REF || "main";
  const res = await githubRequest(
    env,
    `/actions/workflows/${workflow}/dispatches`,
    "POST",
    { ref }
  );
  return res.ok || res.status === 204;
}

async function resetSeenItemsFile(env) {
  const ref = env.GITHUB_REF || "main";
  const getRes = await githubRequest(
    env,
    `/contents/data/seen_items.json?ref=${encodeURIComponent(ref)}`
  );
  let sha = null;
  if (getRes.ok) {
    const fileData = await getRes.json();
    sha = fileData.sha || null;
  } else if (getRes.status !== 404) {
    return false;
  }

  const payload = {
    message: "chore: reset seen_items.json via /reset [skip ci]",
    content: btoa("{}\n"),
    branch: ref,
    ...(sha ? { sha } : {}),
  };
  const putRes = await githubRequest(
    env,
    "/contents/data/seen_items.json",
    "PUT",
    payload
  );
  return putRes.ok || putRes.status === 200 || putRes.status === 201;
}

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function embedReply(title, description, color) {
  return jsonResponse({
    type: 4,
    data: {
      embeds: [
        {
          title,
          description,
          color,
          footer: { text: "RX100M3 Auto Scanner • GitHub Actions + Discord" },
        },
      ],
    },
  });
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("RX100M3 Discord Bot Worker is running.", { status: 200 });
    }

    const bodyText = await request.text();
    const valid = await verifyDiscordSignature(
      request,
      bodyText,
      env.DISCORD_PUBLIC_KEY
    );
    if (!valid) {
      return new Response("Invalid request signature", { status: 401 });
    }

    const interaction = JSON.parse(bodyText);

    // Discord PING verification
    if (interaction.type === 1) {
      return jsonResponse({ type: 1 });
    }

    // Slash Command (APPLICATION_COMMAND)
    if (interaction.type === 2) {
      const cmd = interaction.data?.name;

      if (cmd === "help") {
        return embedReply(
          "📷 Hướng dẫn Bot Săn Sony DSC-RX100M3",
          [
            "Hệ thống tự động quét **Mercari Japan** & **Yahoo Auctions Japan** mỗi **5 tiếng** trên GitHub Actions (miễn phí 24/7).",
            "",
            "**Các lệnh hỗ trợ:**",
            "• `/help` — Xem hướng dẫn sử dụng",
            "• `/start` — Bật lịch quét tự động mỗi 5 tiếng & kích hoạt quét ngay 1 lượt",
            "• `/stop` — Tạm dừng lịch quét tự động (không quét thêm cho đến khi gõ `/start`)",
            "• `/status` — Kiểm tra hệ thống đang BẬT hay TẮT",
            "• `/reset` — Xóa sạch lịch sử `seen_items.json` để lần quét sau báo lại đầy đủ như mới (tùy chọn `scan_now: True` để quét ngay)",
          ].join("\n"),
          0x3498db
        );
      }

      if (cmd === "start") {
        const [enabledOk, dispatchOk] = await Promise.all([
          setScannerEnabled(env, true),
          triggerWorkflowDispatch(env),
        ]);
        if (enabledOk && dispatchOk) {
          return embedReply(
            "▶️ Đã bật Scanner & kích hoạt quét ngay!",
            "GitHub Actions đã bật trạng thái **SCANNER_ENABLED = true** và bắt đầu chạy 1 đợt quét ngay bây giờ. Kết quả (nếu có tin mới hoặc giảm giá ≥ 5%) sẽ tự động gửi vào kênh trong ~1–2 phút!",
            0x2ecc71
          );
        }
        return embedReply(
          "⚠️ Không thể kích hoạt GitHub Actions",
          "Vui lòng kiểm tra lại `GITHUB_TOKEN`, `GITHUB_OWNER`, `GITHUB_REPO` trong Cloudflare Worker.",
          0xe74c3c
        );
      }

      if (cmd === "stop") {
        const ok = await setScannerEnabled(env, false);
        if (ok) {
          return embedReply(
            "⏹️ Đã tạm dừng lịch quét tự động",
            "Đã đặt **SCANNER_ENABLED = false** trên GitHub Actions. Hệ thống sẽ không quét thêm cho đến khi bạn gõ `/start`.",
            0xe74c3c
          );
        }
        return embedReply(
          "⚠️ Lỗi khi tắt Scanner",
          "Không cập nhật được biến `SCANNER_ENABLED` trên GitHub. Kiểm tra quyền `Variables: Read & Write` của `GITHUB_TOKEN`.",
          0xe74c3c
        );
      }

      if (cmd === "status") {
        const enabled = await getScannerEnabled(env);
        if (enabled === null) {
          return embedReply(
            "⚠️ Không đọc được trạng thái",
            "Kiểm tra kết nối GitHub API trong Cloudflare Worker.",
            0xf1c40f
          );
        }
        return embedReply(
          "📊 Trạng thái RX100M3 Scanner",
          enabled
            ? "🟢 **Đang BẬT** — Tự động quét mỗi 5 tiếng trên GitHub Actions."
            : "🔴 **Đang TẮT** — Gõ `/start` để bật lại.",
          enabled ? 0x2ecc71 : 0xe74c3c
        );
      }

      if (cmd === "reset") {
        const options = interaction.data?.options || [];
        const scanNowOpt = options.find((o) => o.name === "scan_now");
        const scanNow = Boolean(scanNowOpt?.value);

        const resetOk = await resetSeenItemsFile(env);
        if (!resetOk) {
          return embedReply(
            "⚠️ Không thể reset dữ liệu",
            "Không cập nhật được `data/seen_items.json` trên GitHub. Vui lòng kiểm tra quyền `Contents: Read & Write` của `GITHUB_TOKEN`.",
            0xe74c3c
          );
        }

        if (scanNow) {
          const dispatchOk = await triggerWorkflowDispatch(env);
          if (dispatchOk) {
            return embedReply(
              "🔄 Đã reset dữ liệu & kích hoạt quét mới ngay!",
              "Đã xóa sạch `data/seen_items.json` về `{}` và kích hoạt chạy quét lại toàn bộ máy từ đầu. Kết quả đầy đủ sẽ gửi về kênh trong ~1–2 phút!",
              0x2ecc71
            );
          }
        }

        return embedReply(
          "🔄 Đã reset sạch dữ liệu theo dõi!",
          "Đã đặt lại `data/seen_items.json` về rỗng (`{}`). Lần quét tiếp theo (hoặc khi bạn gõ `/start`) sẽ quét và gửi lại đầy đủ tất cả máy phù hợp như mới!",
          0x3498db
        );
      }
    }

    return jsonResponse({ error: "Unsupported interaction" }, 400);
  },
};
