"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const titles = {
    summary: [
      "ノードの概要",
      "サービスと接続の状態を、ひとつずつ確認できます。",
    ],
    apps: [
      "サービス・プロセス",
      "サービス全体と親・子プロセスの状態を区別して表示します。",
    ],
    notifications: ["通知テスト", "加盟店のiOSプッシュと空電プッシュSMSを、宛先確認後に送信します。"],
    logs: ["ログ", "許可したサービスのJournalを、必要なときに確認します。"],
    database: [
      "データベース",
      "専用の読み取り資格情報で、許可データだけを参照します。",
    ],
    schedules: [
      "定期処理",
      "crontabとSystemd timerの予定・前回実行を確認します。",
    ],
  };
  const errors = {
    authentication_required:
      "認証が必要です。管理経路から再度アクセスしてください。",
    request_denied:
      "認証・Origin・CSRFの検証に失敗しました。画面を再読み込みしてください。",
    operations_reader_unavailable:
      "OS情報を取得できません。専用helperの導入・権限を確認してください。",
    database_not_configured:
      "DB閲覧は未設定です。専用readアカウントと公開範囲の設定が必要です。",
    database_query_failed:
      "DB照会に失敗しました。権限・接続・承認済み索引を確認してください。",
    collection_not_allowed: "許可されていないデータ範囲です。",
    reader_busy: "取得処理が混み合っています。少し待って再度お試しください。",
    reader_timeout:
      "取得が時間内に完了しませんでした。表示は最新ではありません。",
    invalid_filter_value: "検索値を確認してください。",
    invalid_object_id: "IDは24桁の16進数で入力してください。",
    only_scalar_equality_allowed:
      "検索には単一の完全一致値だけを使用できます。",
    notification_tests_disabled: "通知テストは管理者による設定待ちです。",
    notification_test_busy: "別のテストを処理中です。完了後に操作してください。",
    invalid_test_confirmation: "確認の有効期限が切れたか、送信済みです。宛先を再確認してください。",
    test_sender_unavailable: "テスト処理の結果を確認できません。送信中だった場合は再送せず、着信状況を確認してください。",
    notification_test_not_found: "結果を取得できません。送信済みの可能性があるため、自動再送はしません。",
    merchant_not_found: "指定したログインIDの加盟店が見つかりません。",
    merchant_loginid_not_unique: "ログインIDが重複しているため送信できません。",
    merchant_has_no_push_tokens: "加盟店にプッシュトークンが登録されていません。",
    merchant_lookup_failed: "加盟店を検索できません。DB接続・設定を確認してください。",
    too_many_merchant_targets: "送信先トークンが処理上限（1,000件）を超えています。登録内容を確認してください。",
    merchant_targets_changed_preview_again: "確認後に加盟店のトークン・通知音設定が変更されました。宛先を再確認してください。",
    karaden_authentication_failed: "空電APIが認証エラーで送信リクエストを拒否しました。Token・SecurityCode・送信元IPの許可設定を確認してください。",
    karaden_invalid_phone: "空電APIが電話番号の不正・未指定として受付を拒否しました。",
    karaden_recipient_restricted: "電話番号または送信先の国が制限されています。",
    karaden_provider_internal_error: "空電側の内部エラーにより受付が拒否されました。",
    karaden_request_rejected: "空電APIが送信リクエストの受付を拒否しました。statusを仕様書で確認してください。",
    unrecognized_karaden_status: "未定義の空電statusが返りました。受付成功とは判定できません。",
    out_bound_delivery_disabled: "/out_bound が送信無効（503）として拒否しました。業務アプリの送信許可設定を確認してください。",
    out_bound_request_rejected: "/out_bound がリクエストを拒否しました。下のHTTP・API応答を確認してください。",
    out_bound_transport_error: "/out_bound の応答を確認できません。受付済みの可能性があるため、自動再送しません。",
    out_bound_environment_is_server_managed: "APNsの環境は /out_bound の既存OA送信処理に従います。画面を再読み込みしてください。",
    invalid_phone: "電話番号の形式を確認してください。",
    empty_or_invalid_text: "通知本文を入力してください。",
    apns_payload_too_large: "APNsの本文が長すぎます。短くして再確認してください。",
    network_error: "通信に失敗しました。表示は最新ではありません。",
  };
  let tab = "summary",
    csrf = "",
    busy = false,
    metadata = [],
    timer = null,
    lastSuccess = {};
  const el = (tag, text, className) => {
    const x = document.createElement(tag);
    if (text !== undefined) x.textContent = String(text);
    if (className) x.className = className;
    return x;
  };
  const fmtTime = (value) =>
    value
      ? new Date(value).toLocaleString("ja-JP", {
          hour12: false,
          timeZone: "Asia/Tokyo",
        })
      : "取得不可";
  const scalar = (value) =>
    value === null || value === undefined
      ? "取得不可"
      : typeof value === "object"
        ? JSON.stringify(value)
        : String(value);
  const bytes = (value) => {
    if (typeof value !== "number") return "取得不可";
    return value < 1024 ** 3
      ? (value / 1024 ** 2).toFixed(1) + " MB"
      : (value / 1024 ** 3).toFixed(1) + " GB";
  };
  const pill = (text, style = "") => el("span", text, "pill " + style);
  function showError(error) {
    $("error-banner").hidden = false;
    $("error-banner").textContent =
      errors[error.message] ||
      "取得できませんでした。設定・入力・管理経路を確認してください。";
    $("freshness").textContent = lastSuccess[tab]
      ? "古い表示 · 最終成功 " + fmtTime(lastSuccess[tab])
      : "取得失敗 · 成功した取得はありません";
    $("freshness").classList.add("stale");
  }
  async function api(path, body) {
    const options = {
      credentials: "same-origin",
      cache: "no-store",
      headers: {},
    };
    if (body !== undefined) {
      options.method = "POST";
      options.headers = {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      };
      options.body = JSON.stringify(body);
    }
    const abort = new AbortController();
    options.signal = abort.signal;
    const timeout = setTimeout(() => abort.abort(), 11000);
    try {
      const response = await fetch("/ops/api/" + path, options);
      const result = await response.json();
      if (!response.ok || !result.ok)
        throw new Error(result.error || "network_error");
      return result;
    } catch (error) {
      if (
        error instanceof SyntaxError ||
        error.name === "AbortError" ||
        error instanceof TypeError
      )
        throw new Error("network_error");
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }
  function success(result) {
    lastSuccess[tab] = result.fetched_at;
    $("hostname").textContent = result.hostname || "—";
    $("sidebar-host").textContent = result.hostname || "—";
    $("node-id").textContent = result.node_id;
    $("freshness").textContent =
      "取得(JST) " +
      fmtTime(result.fetched_at) +
      " · 最終成功 " +
      fmtTime(result.fetched_at);
    $("freshness").classList.remove("stale");
    $("error-banner").hidden = true;
  }
  function table(headers, rows, target, onRow) {
    const wrap = el("div", undefined, "table-wrap"),
      table = el("table"),
      head = el("thead"),
      tr = el("tr");
    headers.forEach((h) => tr.append(el("th", h)));
    head.append(tr);
    table.append(head);
    const tbody = el("tbody");
    rows.forEach((row, index) => {
      const r = el("tr");
      row.forEach((value, col) => {
        const cell = el("td");
        if (onRow && col === 0) {
          const b = el("button", scalar(value), "row-button");
          b.type = "button";
          b.addEventListener("click", () => onRow(index));
          cell.append(b);
        } else if (value instanceof Node) {
          cell.append(value);
        } else cell.textContent = scalar(value);
        r.append(cell);
      });
      tbody.append(r);
    });
    table.append(tbody);
    wrap.append(table);
    target.classList.remove("empty");
    target.replaceChildren(wrap);
    if (rows.length === 0)
      target.append(el("p", "該当するデータはありません。", "empty"));
  }
  function row(label, detail, status, style) {
    const r = el("div", undefined, "connection-row"),
      l = el("div", label, "connection-label");
    if (detail) l.append(el("small", detail));
    r.append(l, pill(status, style));
    return r;
  }
  function details(target, entries) {
    target.replaceChildren();
    entries.forEach(([k, v]) => {
      target.append(el("dt", k), el("dd", scalar(v)));
    });
  }
  function summary(data) {
    const permitted = data.delivery_enabled;
    $("metric-delivery").textContent =
      permitted === true ? "有効" : permitted === false ? "無効" : "不明";
    $("metric-load").textContent = Array.isArray(data.load)
      ? data.load.map((x) => Number(x).toFixed(2)).join(" / ")
      : "取得不可";
    $("metric-uptime").textContent =
      typeof data.uptime_seconds === "number"
        ? "稼働 " +
          Math.floor(data.uptime_seconds / 86400) +
          "日 " +
          Math.floor((data.uptime_seconds % 86400) / 3600) +
          "時間"
        : "稼働時間は取得不可";
    for (const key of ["memory", "disk"]) {
      const value = data[key],
        valid =
          value &&
          typeof value.total === "number" &&
          value.total > 0 &&
          typeof value.used === "number";
      $("metric-" + key).textContent = valid
        ? Math.round((value.used / value.total) * 100) + "%"
        : "取得不可";
      $(key + "-detail").textContent = valid
        ? bytes(value.used) + " / " + bytes(value.total)
        : "取得不可";
      $(key + "-meter").style.width = valid
        ? Math.min(100, (value.used / value.total) * 100) + "%"
        : "0%";
    }
    const connection = $("connections");
    connection.replaceChildren();
    for (const port of ["59100", "64800", "8080"]) {
      const item = data.ports?.[port];
      const active = item?.listening;
      connection.append(
        row(
          {
            59100: "WebLink業務アプリ",
            64800: "Dashboard",
            8080: "nginx（検証経路）",
          }[port],
          item?.configured || "設定取得不可",
          active === true
            ? "待受あり"
            : active === false
              ? "待受なし"
              : "取得不可",
          active === true ? "good" : "",
        ),
      );
    }
    connection.append(
      row(
        "業務HTTP（固定GET）",
        "DB・通知先の検査を含みません",
        data.business_http?.state === "responding"
          ? "応答あり"
          : data.business_http?.state === "unavailable"
            ? "応答なし"
            : "取得不可",
        data.business_http?.state === "responding" ? "good" : "",
      ),
    );
    details($("deployment"), [
      ["Dashboard commit", data.dashboard_commit || "未記録"],
      ["業務アプリ commit", data.business_commit || "未記録"],
      [
        "時刻同期",
        data.chrony?.state === "synchronized" ? "同期済み" : "取得不可・未確認",
      ],
      ["操作権限", "閲覧のみ"],
      ["表示対象", "このノードのみ · peerなし"],
    ]);
    const providers = $("providers");
    providers.replaceChildren();
    for (const name of ["APNs", "SMS"]) {
      const value = data.providers?.[name] || {},
        card = el("div", undefined, "provider"),
        heading = el("div", undefined, "provider-title");
      heading.append(
        el("h3", name),
        pill(
          value.configured === true
            ? "設定あり"
            : value.configured === false
              ? "未設定"
              : "不明",
          value.configured === true ? "blue" : "",
        ),
      );
      card.append(heading);
      const list = el("dl");
      for (const [key, label] of [
        ["connectivity", "疎通確認"],
        ["accepted", "プロバイダー受理"],
        ["delivered", "実端末への着信"],
      ]) {
        list.append(
          el("dt", label),
          el("dd", value[key] === "verified" ? "確認済み" : "未確認・記録なし"),
        );
      }
      card.append(list);
      card.append(
        el(
          "p",
          value.last_verified_at
            ? "最終検証 " + fmtTime(value.last_verified_at)
            : "検証日時の記録なし",
        ),
      );
      providers.append(card);
    }
  }
  function services(data) {
    const services = data.services || [];
    table(
      [
        "サービス",
        "状態",
        "自動起動",
        "MainPID",
        "プロセス数",
        "メモリ（unit全体）",
        "再起動回数",
      ],
      services.map((s) => [
        s.unit,
        s.LoadState === "not-found"
          ? pill("unitなし", "warn")
          : s.available
            ? pill(
                s.ActiveState || "不明",
                s.ActiveState === "active"
                  ? "good"
                  : s.ActiveState === "failed"
                    ? "warn"
                    : "",
              )
            : pill("取得不可", "warn"),
        s.UnitFileState,
        s.MainPID,
        s.cgroup?.count,
        typeof s.MemoryCurrent === "number" ? bytes(s.MemoryCurrent) : null,
        s.NRestarts,
      ]),
      $("apps-table"),
      (index) => {
        const s = services[index],
          target = $("process-detail");
        target.hidden = false;
        target.replaceChildren(
          el("h2", s.unit),
          el("p", "MainPIDとcgroup全体を区別して表示します。", "privacy-note"),
        );
        const d = el("dl", undefined, "details");
        details(d, [
          ["LoadState", s.LoadState],
          [
            "ActiveState / SubState",
            [s.ActiveState, s.SubState].map(scalar).join(" / "),
          ],
          ["起動日時", s.ExecMainStartTimestamp],
          ["終了日時", s.ExecMainExitTimestamp],
          ["終了コード", s.ExecMainStatus],
          ["MainPID", s.MainPID],
          ["設定ワーカー数", s.configured_workers],
          ["cgroup全体のプロセス数", s.cgroup?.count],
        ]);
        target.append(d);
        if (s.cgroup?.processes) {
          const t = el("div");
          table(
            ["PID", "親PID", "プロセス名"],
            s.cgroup.processes.map((p) => [p.pid, p.ppid, p.comm]),
            t,
          );
          target.append(t);
        }
      },
    );
  }
  async function logs() {
    const params = new URLSearchParams({
      unit: $("log-unit").value,
      lines: $("log-lines").value,
      search: $("log-search").value,
    });
    const result = await api("logs?" + params);
    const target = $("logs-result");
    target.classList.remove("empty");
    target.replaceChildren();
    for (const r of result.data.records || []) {
      const line = el("div", undefined, "log-row");
      line.append(
        el("span", fmtTime(r.time), "log-time"),
        el("span", r.priority === null ? "—" : "P" + r.priority),
        el("span", r.message, r.masked ? "masked" : ""),
      );
      target.append(line);
    }
    if (!result.data.records?.length)
      target.append(el("p", "該当するログはありません。"));
    if (result.data.truncated)
      target.append(el("p", "読込上限に達したため、一部を打ち切りました。"));
    success(result);
  }
  function syncCollections() {
    const item = metadata.find((x) => x.database === $("db-name").value);
    const target = $("db-collection");
    target.replaceChildren();
    for (const c of item?.collections || []) {
      const o = el("option", c.collection);
      o.value = c.collection;
      target.append(o);
    }
    syncFields();
  }
  function syncFields() {
    const item = metadata
      .find((x) => x.database === $("db-name").value)
      ?.collections.find((x) => x.collection === $("db-collection").value);
    $("db-field").replaceChildren(el("option", "フィルターなし"));
    $("db-field").firstChild.value = "";
    for (const field of item?.query_fields || []) {
      const o = el("option", field);
      o.value = field;
      $("db-field").append(o);
    }
  }
  async function database() {
    const [status, meta] = await Promise.all([api("db/status"), api("db")]);
    const value = status.data;
    $("db-status").textContent =
      value.state === "connected"
        ? "Dashboard専用アカウント: ping成功 · " +
          value.latency_ms +
          " ms · " +
          fmtTime(value.checked_at) +
          "（業務アカウントの正常性は判定しません）"
        : value.state === "not_configured"
          ? "専用DB接続は未設定です。OS・サービス・ログ・定期処理は独立して利用できます。"
          : "専用DB接続に失敗しました。URIや例外の詳細は表示しません。";
    metadata = meta.data.databases || [];
    $("db-name").replaceChildren();
    for (const item of metadata) {
      const o = el("option", item.database);
      o.value = item.database;
      $("db-name").append(o);
    }
    syncCollections();
    for (const input of $("db-form").elements)
      input.disabled = !meta.data.enabled;
    if (!meta.data.enabled)
      $("db-result").textContent =
        "DB・Collection・表示項目の公開設定が必要です。";
    success(meta);
  }
  async function search() {
    const filter = {},
      field = $("db-field").value;
    if (field) {
      let value = $("db-value").value;
      if ($("db-type").value === "number") {
        value = Number(value);
        if (!Number.isFinite(value)) throw new Error("invalid_filter_value");
      }
      if ($("db-type").value === "boolean") {
        if (!["true", "false"].includes(value))
          throw new Error("invalid_filter_value");
        value = value === "true";
      }
      filter[field] = value;
    }
    const result = await api("db/documents", {
      database: $("db-name").value,
      collection: $("db-collection").value,
      filter,
      limit: Number($("db-limit").value),
    });
    documents(result, $("db-result"));
    success(result);
  }
  function documents(result, target, select) {
    const docs = result.data.documents || [],
      headers = [...new Set(docs.flatMap((x) => Object.keys(x)))],
      labels = {
        _id: "レコードID",
        merchant_code: "加盟店コード",
      };
    table(
      headers.map((k) => labels[k] || k),
      docs.map((x) => headers.map((k) => x[k])),
      target,
      select,
    );
    target.prepend(
      el(
        "p",
        "今回の取得件数: " +
          result.data.retrieved_count +
          (result.data.truncated ? " · 上限により打切り" : ""),
        "result-info",
      ),
    );
  }
  let notificationPlan = null, notificationWorking = false, notificationEnabled = false;
  const notificationMessage = (code) => errors[code] || "処理できませんでした（" + code + "）。入力・設定を確認してください。";
  function resetNotificationPlan() {
    notificationPlan = null;
    $("notification-confirmation").hidden = true;
    $("notification-confirm").checked = false;
    $("notification-send").disabled = true;
  }
  function lockNotificationForm(working) {
    notificationWorking = working;
    for (const input of $("notification-form").elements) input.disabled = working || !notificationEnabled;
    $("notification-confirm").disabled = working;
    $("notification-send").disabled = working || !notificationPlan || !$("notification-confirm").checked;
  }
  function describeNotification(result) {
    return (result.operation === "apns" ? "iOSプッシュ / out_bound OA通知 / 加盟店: " + result.loginid_hint : "SMS / 電話番号: " + result.phone_hint)
      + (result.operation === "apns" ? "\n送信先トークン数: " : "\n送信先電話番号数: ") + result.target_count + "件 / 本文: " + result.text_characters + "文字";
  }
  async function followNotificationJob(jobId, phase) {
    lockNotificationForm(true);
    $("notification-result").textContent = phase === "send" ? "送信処理中です。再送せず、このままお待ちください。" : "宛先を確認しています（未送信）。";
    try {
      for (;;) {
        const response = await api("notification-tests/jobs/" + encodeURIComponent(jobId));
        const job = response.data;
        if (job.state === "completed") {
          const result = job.result;
          if (phase === "preview" && result.outcome === "preview") {
            notificationPlan = result.confirmation_id;
            $("notification-preview-detail").textContent = describeNotification(result);
            $("notification-confirmation").hidden = false;
            $("notification-confirmation").scrollIntoView({block: "center", behavior: "smooth"});
            $("notification-result").classList.remove("notification-error");
            $("notification-result").textContent = "宛先確認が完了しました。まだ送信していません。上の確認チェックを付けて「テスト送信する」を押してください。";
          } else {
            resetNotificationPlan();
            let text = result.outcome === "error" ? notificationMessage(result.error) : (result.operation ? describeNotification(result) + "\n" : "");
            if (result.outcome === "submitted") text += "/out_bound がOA通知を受け付けました。APNs送信は非同期のため、このAPI応答だけではAPNs受理・着信は判定できません。端末で着信を確認してください。";
            else if (result.outcome === "accepted" && result.operation === "sms") text += "空電APIが送信リクエストを受け付けました（status: 100）。message ID: " + (result.karaden_message_id || "未取得・要確認") + "\n端末で着信を確認してください。";
            else if (result.outcome === "rejected") text += (result.karaden_status ? "受付失敗 / 空電status: " + result.karaden_status + "\n" : "") + notificationMessage(result.error);
            else if (result.outcome !== "error") text += notificationMessage(result.error || "test_sender_unavailable");
            $("notification-result").classList.toggle("notification-error", !["accepted", "submitted"].includes(result.outcome));
            if (result.request_path) text += "\n要求先: POST " + result.request_path + " / class=" + result.request_class + " / mode=" + result.request_mode;
            if (result.out_bound_response) text += "\n/out_bound HTTP: " + result.http_status + "\nAPI応答: " + JSON.stringify(result.out_bound_response);
            $("notification-result").textContent = text + "\n処理日時: " + fmtTime(job.completed_at);
          }
          success(response);
          return;
        }
        if (phase === "send" && job.target_count) $("notification-result").textContent = job.target_count + "件の送信先トークンへ送信処理中です。再送せず、お待ちください。";
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
    } catch (error) {
      resetNotificationPlan();
      $("notification-result").textContent = notificationMessage(error.message) + (phase === "send" ? "\n結果が不明です。着信を確認するまで再送しないでください。" : "");
    } finally { lockNotificationForm(false); }
  }
  $("notification-kind").addEventListener("change", () => {
    const apns = $("notification-kind").value === "apns";
    $("notification-apns-fields").hidden = !apns;
    $("notification-phone-field").hidden = apns;
    $("notification-text").value = apns ? "HTTP/2によるプッシュ送信テスト" : "";
    $("notification-kind-note").textContent = apns ? "加盟店の登録トークン全件へ送信します（空欄・重複を除く）。最初の「宛先を確認」では送信しません。" : "指定番号1件へSMSを送信します。最初の「宛先を確認」では送信しません。";
    resetNotificationPlan();
  });
  $("notification-form").addEventListener("input", resetNotificationPlan);
  $("notification-confirm").addEventListener("change", () => lockNotificationForm(notificationWorking));
  $("notification-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (notificationWorking || !notificationEnabled) return;
    resetNotificationPlan(); lockNotificationForm(true);
    $("notification-result").classList.remove("notification-error");
    const kind = $("notification-kind").value;
    const body = {kind, text: $("notification-text").value};
    if (kind === "apns") Object.assign(body, {loginid: $("notification-loginid").value, environment: $("notification-environment").value});
    else body.phone = $("notification-phone").value;
    try { const response = await api("notification-tests/preview", body); await followNotificationJob(response.data.job_id, "preview"); }
    catch (error) { $("notification-result").textContent = notificationMessage(error.message); lockNotificationForm(false); }
  });
  $("notification-send").addEventListener("click", async () => {
    if (notificationWorking || !notificationPlan || !$("notification-confirm").checked) return;
    const confirmation = notificationPlan;
    resetNotificationPlan(); lockNotificationForm(true);
    $("notification-result").classList.remove("notification-error");
    try {
      const response = await api("notification-tests/send", {confirmation_id: confirmation, confirmed: true});
      sessionStorage.setItem("weblink-notification-job", response.data.job_id);
      await followNotificationJob(response.data.job_id, "send");
    } catch (error) { $("notification-result").textContent = notificationMessage(error.message) + "\n受付済みの可能性があります。自動再送はしません。"; lockNotificationForm(false); }
  });
  async function schedules() {
    const result = await api("schedules"),
      target = $("cron-result");
    target.classList.remove("empty");
    target.replaceChildren();
    for (const item of result.data.crontabs || []) {
      const group = el("div", undefined, "cron-group");
      group.append(
        el(
          "h3",
          item.user +
            " · " +
            ({
              absent: "登録なし",
              available: "取得済み",
              unavailable: "取得不可",
            }[item.state] || "不明"),
        ),
      );
      if (item.entries?.length) {
        const t = el("div");
        table(
          ["予定", "実行ファイル・引数"],
          item.entries.map((x) => [x.schedule, x.command]),
          t,
        );
        group.append(t);
      }
      if (item.truncated)
        group.append(el("p", "読込上限により一部非表示", "result-info"));
      target.append(group);
    }
    if (result.data.state === "unavailable")
      $("timers-result").textContent = "Timer情報は取得できません。";
    else
      table(
        ["Timer", "状態", "自動起動", "前回", "次回"],
        (result.data.timers || []).map((x) => [
          x.unit,
          x.active,
          x.enabled,
          fmtTime(x.last),
          fmtTime(x.next),
        ]),
        $("timers-result"),
      );
    success(result);
  }
  async function guard(fn) {
    if (busy) return;
    busy = true;
    $("refresh").disabled = true;
    $("freshness").textContent = "取得中…";
    try {
      await fn();
    } catch (error) {
      showError(error);
    } finally {
      busy = false;
      $("refresh").disabled = false;
    }
  }
  async function refresh() {
    await guard(async () => {
      if (tab === "summary") {
        const r = await api("summary");
        summary(r.data);
        success(r);
      } else if (tab === "apps") {
        const r = await api("apps");
        services(r.data);
        success(r);
      } else if (tab === "database") await database();
      else if (tab === "logs") await logs();
      else if (tab === "schedules") await schedules();
    });
  }
  function plan() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!document.hidden && ["summary", "apps"].includes(tab) && !busy)
        await refresh();
      plan();
    }, 15000);
  }
  document.querySelectorAll("[data-tab]").forEach((button) =>
    button.addEventListener("click", () => {
      if (busy) return;
      tab = button.dataset.tab;
      document.querySelectorAll("[data-tab]").forEach((b) => {
        const selected = b === button;
        b.classList.toggle("selected", selected);
        if (selected) b.setAttribute("aria-current", "page");
        else b.removeAttribute("aria-current");
      });
      document
        .querySelectorAll(".panel")
        .forEach((p) => p.classList.toggle("active", p.id === "panel-" + tab));
      $("page-title").textContent = titles[tab][0];
      $("page-description").textContent = titles[tab][1];
      $("error-banner").hidden = true;
      $("freshness").textContent = lastSuccess[tab]
        ? "最終成功 " + fmtTime(lastSuccess[tab])
        : "未取得 · 手動更新";
      if (["summary", "apps", "database"].includes(tab)) refresh();
      plan();
    }),
  );
  $("refresh").addEventListener("click", refresh);
  $("db-name").addEventListener("change", syncCollections);
  $("db-collection").addEventListener("change", syncFields);
  for (const [id, fn] of [
    ["log-form", logs],
    ["db-form", search],
  ])
    $(id).addEventListener("submit", (event) => {
      event.preventDefault();
      guard(fn);
    });
  document.addEventListener("visibilitychange", plan);
  (async () => {
    try {
      const result = await api("session");
      csrf = result.data.csrf;
      $("current-user").textContent = result.data.user;
      notificationEnabled = result.data.notification_tests_enabled === true;
      lockNotificationForm(false);
      if (!notificationEnabled) $("notification-status").textContent = errors.notification_tests_disabled;
      const previousJob = sessionStorage.getItem("weblink-notification-job");
      if (notificationEnabled && previousJob) followNotificationJob(previousJob, "send");
      $("node-id").textContent = result.node_id;
      $("hostname").textContent = result.hostname;
      $("sidebar-host").textContent = result.hostname;
      await refresh();
      plan();
    } catch (error) {
      showError(error);
    }
  })();
})();
