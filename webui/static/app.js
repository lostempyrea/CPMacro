(() => {
  const REQUIRED_TEMPLATES = [
    "rage_roll.png",
    "diaboli_roll.png",
    "skip_btn.png",
    "rage_card.png",
    "locked_badge.png",
  ];

  const COORD_LABELS = {
    cauldron_open_recipe_btn: "Cauldron: Nút mở Công thức (Recipe)",
    cauldron_search_input: "Cauldron: Ô tìm kiếm công thức",
    cauldron_rage_recipe: "Cauldron: Công thức Rage Potion",
    speed_qty_input: "Cauldron: Ô nhập số lượng Speed",
    speed_add_btn: "Cauldron: Nút Add Speed Potion",
    diaboli_add_btn: "Cauldron: Nút Add Diaboli",
    rage_add_btn: "Cauldron: Nút Add Rage",
    add_everything_btn: "Cauldron: Nút Add Everything",
    craft_btn: "Cauldron: Nút Craft",
    modal_close_btn: "Cauldron: Nút Đóng Popup/Modal (X)",
    cauldron_close_btn: "Cauldron: Nút Đóng (X)",
    auto_roll_btn: "HUD: Nút Auto Roll",
    storage_open_btn: "HUD: Nút mở Aura Storage",
    storage_search_input: "Storage: Ô tìm kiếm",
    storage_slot_1: "Storage: Slot #1",
    storage_purge_slot: "Storage: Slot #6 (Override)",
    storage_lock_indicator: "Storage: Vị trí khóa (Lock)",
    storage_remove_btn: "Storage: Nút Remove",
    storage_confirm_btn: "Storage: Nút Confirm Xóa",
    storage_close_btn: "Storage: Nút Đóng (X)",
    popup_equip_btn: "Popup: Nút Equip",
    popup_skip_btn: "Popup: Nút Skip",
    play_btn: "Màn Hình Chính: Nút Play",
    disconnect_reconnect_btn: "Mất Kết Nối: Nút Reconnect",
    collection_btn: "HUD: Nút Collection (Căn Camera MMacro)",
    exit_collection_btn: "Collection: Nút Đóng (X)",
    chat_toggle_btn: "HUD: Nút Ẩn/Hiện Chat (TopBar)",
    hud_menu_btn: "HUD: Nút Menu",
    menu_settings_btn: "Menu: Nút Settings",
    settings_rolling_tab: "Settings: Tab Rolling",
    settings_aura_filter_open_btn: "Settings: Nút Open Aura Filter",
    aura_filter_scroll_point: "Aura Filter: Điểm cuộn danh sách",
    aura_filter_close_btn: "Aura Filter: Nút Đóng (X)",
  };

  let currentConfig = null;
  let calMode = "point"; // "point" | "crop"
  let snapshotImg = null;
  let dragStart = null;
  let dragRect = null; // {rx, ry, rw, rh}
  let bgAuthAutoStateInitialized = false;
  let dismissedUpdateVersion = null;
  let latestUpdateStatus = null;
  let updatePollTimer = null;
  let restartWatchActive = false;

  const $ = (id) => document.getElementById(id);

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.remove("active");
        b.setAttribute("aria-selected", "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      const panel = $(`tab-${btn.dataset.tab}`);
      if (panel) panel.classList.add("active");
      if (btn.dataset.tab === "calibrate" && !snapshotImg) {
        loadSnapshot();
      }
    });
  });

  function formatDuration(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return m > 0 ? `${m}m ${rem}s` : `${rem}s`;
  }

  function updateStateBadge(state) {
    const el = $("stateBadge");
    if (!el) return;
    el.textContent = state;
    el.className = "state-badge";
    if (state === "STOPPED") el.classList.add("state-stopped");
    else if (state === "PAUSED") el.classList.add("state-paused");
    else if (state === "OUT_OF_POTIONS") el.classList.add("state-paused");
    else if (state === "RARE_AURA_PAUSED") el.classList.add("state-emergency");
    else if (state === "DISCONNECT_RECOVERY") el.classList.add("state-warning");
    else if (state === "OUT_OF_POTION_CLEANUP") el.classList.add("state-warning");
    else el.classList.add("state-active");
  }

  function formatPct(val) {
    return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(1)}%` : "--";
  }

  function formatMb(val) {
    return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(1)} MB` : "--";
  }

  function renderResources(resources, state) {
    const res = resources && typeof resources === "object" ? resources : {};
    if ($("resRobloxCpu")) $("resRobloxCpu").textContent = formatPct(res.roblox_cpu_pct);
    if ($("resRobloxRam")) $("resRobloxRam").textContent = formatMb(res.roblox_ram_mb);
    if ($("resCpMacroCpu")) $("resCpMacroCpu").textContent = formatPct(res.cpmacro_cpu_pct);
    if ($("resCpMacroRam")) $("resCpMacroRam").textContent = formatMb(res.cpmacro_ram_mb);

    const sumEl = $("resLimitsSummary");
    if (!sumEl) return;
    const lim = res.limits && typeof res.limits === "object" ? res.limits : null;
    if (!lim) {
      sumEl.textContent = "--";
      return;
    }
    const parts = [];
    if (res.boost_mode) {
      const idleStates = ["STOPPED", "PAUSED", "RARE_AURA_PAUSED", "OUT_OF_POTIONS"];
      parts.push(
        idleStates.includes(state) ? "100% CPU (Đang dừng)" : "BOOST 100% (Đi bộ)"
      );
    } else if (lim.enabled) {
      const coresText = lim.max_cpu_cores > 0 ? `${lim.max_cpu_cores} nhân` : "Tất cả nhân";
      parts.push(`CPU ${lim.cpu_cap_percent}% (${coresText})`);
      parts.push(`Priority: ${lim.priority}`);
    } else {
      parts.push("Giới hạn CPU: Tắt");
    }
    parts.push(
      lim.ram_trim_interval_sec > 0
        ? `Trim RAM: ${lim.ram_trim_interval_sec}s`
        : "Trim RAM: Tắt"
    );
    if (typeof res.last_trim_age_sec === "number" && Number.isFinite(res.last_trim_age_sec)) {
      parts.push(`Dọn gần nhất: ${Math.round(res.last_trim_age_sec)}s trước`);
    }
    sumEl.textContent = parts.join(" · ");
  }

  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      updateStateBadge(s.state);
      if ($("appVersionBadge") && s.version) {
        const ver = String(s.version);
        $("appVersionBadge").textContent = ver.startsWith("v") ? ver : `v${ver}`;
      }
      if ($("windowStatus")) $("windowStatus").textContent = s.window_status || "DETACHED";
      if ($("activeInputMode")) $("activeInputMode").textContent = s.input_mode || "background";
      if ($("statCrafts")) $("statCrafts").textContent = String(s.crafts_triggered ?? 0);
      if ($("statPurged")) $("statPurged").textContent = String(s.purged_rage_count ?? 0);
      if ($("statNextPurge")) $("statNextPurge").textContent = formatDuration(s.next_purge_in_sec);
      if ($("statUptime")) $("statUptime").textContent = formatDuration(s.uptime_sec);
      renderResources(s.resources, s.state);

      const errEl = $("errorBanner");
      if (errEl) {
        if (s.last_error) {
          errEl.textContent = s.last_error;
          errEl.classList.remove("hidden");
        } else {
          errEl.classList.add("hidden");
        }
      }

      const present = new Set(s.templates_present || []);
      const pills = $("templatePills");
      if (pills) {
        pills.replaceChildren();
        REQUIRED_TEMPLATES.forEach((name) => {
          const span = document.createElement("span");
          const ok = present.has(name);
          span.className = `pill ${ok ? "ok" : "missing"}`;
          const dot = document.createElement("span");
          dot.className = "pill-dot";
          span.appendChild(dot);
          span.appendChild(document.createTextNode(ok ? name : `${name} (chưa cắt)`));
          pills.appendChild(span);
        });
      }
      const readyCount = ["rage_roll.png", "diaboli_roll.png"].filter((n) => present.has(n)).length;
      if ($("templateStatusText")) {
        $("templateStatusText").textContent =
          readyCount >= 1
            ? `Đã có ${readyCount}/2 mẫu nhận diện popup`
            : "Chưa có mẫu popup (Fail-Closed sẽ tạm dừng)";
      }
    } catch (_) {
      // Ignore transient poll error
    }
  }

  async function refreshWindows() {
    const sel = $("windowSelect");
    if (!sel) return;
    try {
      const data = await api("/api/windows");
      const wins = data.windows || [];
      sel.replaceChildren();
      if (wins.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "Không tìm thấy cửa sổ Roblox đang mở";
        sel.appendChild(opt);
      } else {
        wins.forEach((w) => {
          const opt = document.createElement("option");
          opt.value = String(w.hwnd);
          opt.textContent = `${w.title} (HWND ${w.hwnd} · ${w.width}x${w.height}${w.minimized ? " · MINIMIZED" : ""})`;
          sel.appendChild(opt);
        });
      }
    } catch (err) {
      sel.replaceChildren();
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = `Lỗi quét cửa sổ: ${err.message}`;
      sel.appendChild(opt);
    }
  }

  if ($("btnRefreshWindows")) {
    $("btnRefreshWindows").addEventListener("click", refreshWindows);
  }
  if ($("btnAttach")) {
    $("btnAttach").addEventListener("click", async () => {
      const sel = $("windowSelect");
      const hwnd = Number(sel ? sel.value : 0);
      if (!hwnd) return;
      await api("/api/attach", "POST", { hwnd });
      await refreshStatus();
    });
  }

  async function sendControl(action) {
    try {
      await api("/api/control", "POST", { action });
    } catch (err) {
      const errEl = $("errorBanner");
      if (errEl) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    }
    await refreshStatus();
  }

  async function startAutoAfkWithBackground() {
    try {
      const bg = await api("/api/background_status");
      if (bg && (!bg.bg_worker_active || bg.host_running === false) && !bg.is_in_child_session && bg.has_saved_auth) {
        await savePrivateServerLinkIfNeeded();
        showChildSessionMsg("Đang mở Child Session & tự động bắt đầu Auto AFK...");
        const launchRes = await api("/api/launch_child_session", "POST", {
          width: 1920,
          height: 1080,
          reattach_host: !!bg.bg_worker_active,
        });
        showChildSessionMsg(launchRes.message || "Đã khởi chạy Child Session...");
        for (let i = 0; i < 35; i += 1) {
          await new Promise((r) => setTimeout(r, 1000));
          try {
            const st = await api("/api/background_status");
            if (st && st.bg_worker_active) break;
          } catch {
            // keep waiting until worker IPC comes online
          }
        }
        await refreshBackgroundStatus();
      }
    } catch (err) {
      showChildSessionMsg(`Không thể tự mở Child Session: ${err.message}`, true);
    }
    await sendControl("start_full_afk");
  }

  if ($("btnStart")) $("btnStart").addEventListener("click", () => sendControl("start"));
  if ($("btnStartFullAfk")) $("btnStartFullAfk").addEventListener("click", startAutoAfkWithBackground);
  if ($("btnPause")) $("btnPause").addEventListener("click", () => sendControl("pause"));
  if ($("btnStop")) $("btnStop").addEventListener("click", () => sendControl("stop"));
  if ($("btnPurgeNow")) $("btnPurgeNow").addEventListener("click", () => sendControl("purge_now"));
  if ($("btnWalkNow")) $("btnWalkNow").addEventListener("click", () => sendControl("walk_to_cauldron"));
  if ($("btnConfigureAuraFilter")) {
    $("btnConfigureAuraFilter").addEventListener("click", () => sendControl("configure_aura_filter"));
  }

  function showResOptMsg(msg, isErr = false) {
    const el = $("resOptMsg");
    if (!el) return;
    el.textContent = msg;
    el.className = isErr ? "alert" : "toast";
    setTimeout(() => el.classList.add("hidden"), 3500);
  }

  if ($("btnOptimizeNow")) {
    $("btnOptimizeNow").addEventListener("click", async () => {
      try {
        const res = await api("/api/optimize_now", "POST", {});
        if (res.resources) {
          renderResources(res.resources);
        }
        showResOptMsg("Đã dọn RAM và áp dụng tối ưu CPU/Priority");
      } catch (err) {
        showResOptMsg(`Lỗi tối ưu tài nguyên: ${err.message}`, true);
      }
      await refreshStatus();
    });
  }

  // Config loading & saving
  function populateSettings(cfg) {
    currentConfig = cfg;
    if ($("cfg_input_mode")) $("cfg_input_mode").value = cfg.input_mode;
    if ($("cfg_purge_interval_minutes")) $("cfg_purge_interval_minutes").value = cfg.purge_interval_minutes;
    if ($("cfg_keep_rage_count")) $("cfg_keep_rage_count").value = cfg.keep_rage_count;
    if ($("cfg_keep_diaboli_count")) $("cfg_keep_diaboli_count").value = cfg.keep_diaboli_count ?? 3;
    if ($("cfg_max_deletes_per_purge")) $("cfg_max_deletes_per_purge").value = cfg.max_deletes_per_purge;
    if ($("cfg_click_delay_ms")) $("cfg_click_delay_ms").value = cfg.click_delay_ms;
    if ($("cfg_cycle_delay_ms")) $("cfg_cycle_delay_ms").value = cfg.cycle_delay_ms;
    if ($("cfg_click_hold_ms")) $("cfg_click_hold_ms").value = cfg.click_hold_ms;
    if ($("cfg_idle_wait_ms")) $("cfg_idle_wait_ms").value = cfg.idle_wait_ms;
    if ($("cfg_anti_afk_interval_sec")) $("cfg_anti_afk_interval_sec").value = cfg.anti_afk_interval_sec;
    if ($("cfg_template_match_threshold")) $("cfg_template_match_threshold").value = cfg.template_match_threshold;
    if ($("cfg_notify_every_n_crafts")) $("cfg_notify_every_n_crafts").value = cfg.notify_every_n_crafts;
    if ($("cfg_discord_webhook_url")) $("cfg_discord_webhook_url").value = cfg.discord_webhook_url || "";
    if ($("cfg_use_add_everything")) $("cfg_use_add_everything").checked = cfg.use_add_everything !== false;
    if ($("cfg_enable_scheduled_purge")) $("cfg_enable_scheduled_purge").checked = !!cfg.enable_scheduled_purge;
    if ($("cfg_type_speed_qty")) $("cfg_type_speed_qty").checked = !!cfg.type_speed_qty;
    if ($("cfg_send_wm_activate")) $("cfg_send_wm_activate").checked = !!cfg.send_wm_activate;
    if ($("cfg_close_local_roblox_on_bg")) {
      $("cfg_close_local_roblox_on_bg").checked = cfg.close_local_roblox_on_bg !== false;
    }
    if ($("bgPrivateServerLink")) {
      $("bgPrivateServerLink").value = cfg.private_server_link || "";
    }
    if ($("cfg_eco_capture_mode")) {
      $("cfg_eco_capture_mode").checked = cfg.eco_capture_mode !== false;
    }
    if ($("cfg_auto_check_updates")) {
      $("cfg_auto_check_updates").checked = cfg.auto_check_updates !== false;
    }

    const ro = cfg.resource_opt || {};
    if ($("cfg_res_enabled")) $("cfg_res_enabled").checked = ro.enabled !== false;
    if ($("cfg_res_cpu_cap")) $("cfg_res_cpu_cap").value = ro.roblox_cpu_cap_percent ?? 35;
    if ($("cfg_res_priority")) $("cfg_res_priority").value = ro.roblox_priority || "below_normal";
    if ($("cfg_res_max_cores")) $("cfg_res_max_cores").value = ro.roblox_max_cpu_cores ?? 0;
    if ($("cfg_res_ram_trim_sec")) $("cfg_res_ram_trim_sec").value = ro.ram_trim_interval_sec ?? 60;
    if ($("cfg_res_fps_cap")) $("cfg_res_fps_cap").value = ro.roblox_fps_cap ?? 0;
    if ($("cfg_res_boost_walk")) $("cfg_res_boost_walk").checked = ro.boost_during_join_and_walk !== false;
    if ($("cfg_res_cleanup_webview2")) $("cfg_res_cleanup_webview2").checked = ro.cleanup_webview2 !== false;
    if ($("cfg_res_kill_startup")) $("cfg_res_kill_startup").checked = ro.kill_child_startup_apps !== false;

    const afk = cfg.afk_automation || {};
    if ($("cfg_afk_auto_click_play")) $("cfg_afk_auto_click_play").checked = afk.auto_click_play !== false;
    if ($("cfg_afk_auto_enable_auto_roll")) $("cfg_afk_auto_enable_auto_roll").checked = afk.auto_enable_auto_roll !== false;
    if ($("cfg_afk_auto_open_cauldron")) $("cfg_afk_auto_open_cauldron").checked = afk.auto_open_cauldron_on_start !== false;
    if ($("cfg_afk_auto_walk")) $("cfg_afk_auto_walk").checked = !!afk.auto_walk_to_cauldron;
    if ($("cfg_afk_auto_reconnect")) $("cfg_afk_auto_reconnect").checked = afk.auto_reconnect !== false;
    if ($("cfg_afk_reset_before_walk")) $("cfg_afk_reset_before_walk").checked = afk.reset_before_walk !== false;
    if ($("cfg_afk_align_camera")) $("cfg_afk_align_camera").checked = afk.use_collection_camera_align !== false;
    if ($("cfg_afk_tilt_up")) $("cfg_afk_tilt_up").checked = afk.use_camera_tilt_up !== false;
    if ($("cfg_afk_log_watcher")) $("cfg_afk_log_watcher").checked = afk.use_roblox_log_watcher !== false;
    if ($("cfg_afk_smart_start")) $("cfg_afk_smart_start").checked = afk.smart_start_detect !== false;
    if ($("cfg_afk_skip_loading")) $("cfg_afk_skip_loading").checked = !!afk.skip_loading_clicks;
    if ($("dash_skip_loading")) $("dash_skip_loading").checked = !!afk.skip_loading_clicks;
    if ($("cfg_afk_verify_cauldron")) $("cfg_afk_verify_cauldron").checked = afk.verify_cauldron_after_walk !== false;
    if ($("cfg_afk_rewalk_on_fail")) $("cfg_afk_rewalk_on_fail").checked = afk.re_walk_if_reopen_fails !== false;
    if ($("cfg_afk_auto_aura_filter")) $("cfg_afk_auto_aura_filter").checked = afk.auto_configure_aura_filter !== false;
    if ($("cfg_afk_route_preset")) $("cfg_afk_route_preset").value = afk.route_preset || "mmacro_free";
    if ($("cfg_afk_walkspeed")) $("cfg_afk_walkspeed").value = afk.walkspeed_multiplier ?? 1.0;
    if ($("cfg_afk_respawn_wait_ms")) $("cfg_afk_respawn_wait_ms").value = afk.respawn_wait_ms ?? 5500;
    if ($("cfg_afk_walk_retries")) $("cfg_afk_walk_retries").value = afk.walk_max_retries ?? 3;
    if ($("cfg_afk_rejoin_grace")) $("cfg_afk_rejoin_grace").value = afk.rejoin_grace_sec ?? 5.0;
    if ($("cfg_afk_freeze_timeout")) $("cfg_afk_freeze_timeout").value = afk.freeze_timeout_sec ?? 90.0;
    if ($("cfg_afk_join_timeout")) $("cfg_afk_join_timeout").value = afk.join_timeout_sec ?? 120.0;
    if ($("cfg_stella_portal_steps")) {
      $("cfg_stella_portal_steps").value = JSON.stringify(afk.stella_portal_steps || [], null, 2);
    }

    const coordSel = $("coordSelect");
    if (coordSel) {
      const prev = coordSel.value;
      coordSel.replaceChildren();
      Object.keys(cfg.coords || {}).forEach((k) => {
        const opt = document.createElement("option");
        opt.value = k;
        const pt = cfg.coords[k];
        const ptStr = pt ? `(${pt[0].toFixed(3)}, ${pt[1].toFixed(3)})` : "(auto grid)";
        opt.textContent = `${COORD_LABELS[k] || k} ${ptStr}`;
        coordSel.appendChild(opt);
      });
      if (prev && cfg.coords && prev in cfg.coords) coordSel.value = prev;
    }
    drawCanvas();
  }

  async function loadConfig() {
    const cfg = await api("/api/config");
    populateSettings(cfg);
  }

  function showToast(msg, isErr = false) {
    const t = $("settingsToast");
    if (!t) return;
    t.textContent = msg;
    t.className = isErr ? "alert" : "toast";
    setTimeout(() => t.classList.add("hidden"), 3000);
  }

  function showDashSkipStatus(msg, isErr = false) {
    const el = $("dashSkipStatus");
    if (!el) return;
    el.textContent = msg;
    el.className = isErr ? "alert" : "hint";
    el.classList.remove("hidden");
    if (!isErr) {
      setTimeout(() => {
        if (el.textContent === msg) el.classList.add("hidden");
      }, 2500);
    }
  }

  if ($("dash_skip_loading")) {
    $("dash_skip_loading").addEventListener("change", async function () {
      const checked = !!this.checked;
      if ($("cfg_afk_skip_loading")) $("cfg_afk_skip_loading").checked = checked;
      try {
        const res = await api("/api/config", "POST", {
          afk_automation: { skip_loading_clicks: checked },
        });
        if (res && res.config) {
          populateSettings(res.config);
        }
        showDashSkipStatus(
          checked
            ? "Đã bật bỏ qua màn hình tải để vào nhanh"
            : "Đã tắt bỏ qua màn hình tải (chờ tải xong rồi bấm Play)"
        );
      } catch (err) {
        const fallback = !!(
          currentConfig &&
          currentConfig.afk_automation &&
          currentConfig.afk_automation.skip_loading_clicks
        );
        this.checked = fallback;
        if ($("cfg_afk_skip_loading")) $("cfg_afk_skip_loading").checked = fallback;
        showDashSkipStatus(`Lỗi cập nhật bỏ qua màn hình tải: ${err.message}`, true);
      }
    });
  }

  if ($("cfg_afk_skip_loading")) {
    $("cfg_afk_skip_loading").addEventListener("change", function () {
      if ($("dash_skip_loading")) $("dash_skip_loading").checked = !!this.checked;
    });
  }

  if ($("settingsForm")) {
    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();

      let parsedSteps = [];
      const stepsEl = $("cfg_stella_portal_steps");
      if (stepsEl) {
        try {
          const rawParsed = JSON.parse(stepsEl.value);
          if (
            !Array.isArray(rawParsed) ||
            !rawParsed.every((item) => item && typeof item === "object" && !Array.isArray(item))
          ) {
            showToast("Lỗi JSON trong chuỗi bước đi Stella's Portal: phải là mảng các object", true);
            return;
          }
          parsedSteps = rawParsed;
        } catch (jsonErr) {
          showToast(`Lỗi cú pháp JSON bước đi Stella's Portal: ${jsonErr.message}`, true);
          return;
        }
      }

      const patch = {
        input_mode: $("cfg_input_mode") ? $("cfg_input_mode").value : "background",
        purge_interval_minutes: Number($("cfg_purge_interval_minutes").value),
        keep_rage_count: Number($("cfg_keep_rage_count").value),
        keep_diaboli_count: $("cfg_keep_diaboli_count") ? Number($("cfg_keep_diaboli_count").value) : 3,
        max_deletes_per_purge: Number($("cfg_max_deletes_per_purge").value),
        click_delay_ms: Number($("cfg_click_delay_ms").value),
        cycle_delay_ms: Number($("cfg_cycle_delay_ms").value),
        click_hold_ms: Number($("cfg_click_hold_ms").value),
        idle_wait_ms: Number($("cfg_idle_wait_ms").value),
        anti_afk_interval_sec: Number($("cfg_anti_afk_interval_sec").value),
        template_match_threshold: Number($("cfg_template_match_threshold").value),
        notify_every_n_crafts: Number($("cfg_notify_every_n_crafts").value),
        discord_webhook_url: $("cfg_discord_webhook_url").value.trim(),
        use_add_everything: $("cfg_use_add_everything").checked,
        enable_scheduled_purge: $("cfg_enable_scheduled_purge").checked,
        type_speed_qty: $("cfg_type_speed_qty").checked,
        send_wm_activate: $("cfg_send_wm_activate").checked,
        close_local_roblox_on_bg: $("cfg_close_local_roblox_on_bg") ? $("cfg_close_local_roblox_on_bg").checked : true,
        eco_capture_mode: $("cfg_eco_capture_mode") ? $("cfg_eco_capture_mode").checked : true,
        auto_check_updates: $("cfg_auto_check_updates") ? $("cfg_auto_check_updates").checked : true,
        private_server_link: $("bgPrivateServerLink") ? $("bgPrivateServerLink").value.trim() : "",
        resource_opt: {
          enabled: $("cfg_res_enabled") ? $("cfg_res_enabled").checked : true,
          roblox_cpu_cap_percent: Number($("cfg_res_cpu_cap") ? $("cfg_res_cpu_cap").value : 35),
          roblox_priority: $("cfg_res_priority") ? $("cfg_res_priority").value : "below_normal",
          roblox_max_cpu_cores: Number($("cfg_res_max_cores") ? $("cfg_res_max_cores").value : 0),
          ram_trim_interval_sec: Number($("cfg_res_ram_trim_sec") ? $("cfg_res_ram_trim_sec").value : 60),
          roblox_fps_cap: Number($("cfg_res_fps_cap") ? $("cfg_res_fps_cap").value : 0),
          boost_during_join_and_walk: $("cfg_res_boost_walk") ? $("cfg_res_boost_walk").checked : true,
          cleanup_webview2: $("cfg_res_cleanup_webview2") ? $("cfg_res_cleanup_webview2").checked : true,
          kill_child_startup_apps: $("cfg_res_kill_startup") ? $("cfg_res_kill_startup").checked : true,
        },
        afk_automation: {
          auto_click_play: $("cfg_afk_auto_click_play") ? $("cfg_afk_auto_click_play").checked : true,
          auto_enable_auto_roll: $("cfg_afk_auto_enable_auto_roll") ? $("cfg_afk_auto_enable_auto_roll").checked : true,
          auto_open_cauldron_on_start: $("cfg_afk_auto_open_cauldron") ? $("cfg_afk_auto_open_cauldron").checked : true,
          auto_walk_to_cauldron: $("cfg_afk_auto_walk") ? $("cfg_afk_auto_walk").checked : false,
          auto_reconnect: $("cfg_afk_auto_reconnect") ? $("cfg_afk_auto_reconnect").checked : true,
          reset_before_walk: $("cfg_afk_reset_before_walk") ? $("cfg_afk_reset_before_walk").checked : true,
          use_collection_camera_align: $("cfg_afk_align_camera") ? $("cfg_afk_align_camera").checked : true,
          use_camera_tilt_up: $("cfg_afk_tilt_up") ? $("cfg_afk_tilt_up").checked : true,
          use_roblox_log_watcher: $("cfg_afk_log_watcher") ? $("cfg_afk_log_watcher").checked : true,
          smart_start_detect: $("cfg_afk_smart_start") ? $("cfg_afk_smart_start").checked : true,
          skip_loading_clicks: $("cfg_afk_skip_loading") ? $("cfg_afk_skip_loading").checked : false,
          verify_cauldron_after_walk: $("cfg_afk_verify_cauldron") ? $("cfg_afk_verify_cauldron").checked : true,
          re_walk_if_reopen_fails: $("cfg_afk_rewalk_on_fail") ? $("cfg_afk_rewalk_on_fail").checked : true,
          auto_configure_aura_filter: $("cfg_afk_auto_aura_filter") ? $("cfg_afk_auto_aura_filter").checked : true,
          route_preset: $("cfg_afk_route_preset") ? $("cfg_afk_route_preset").value : "mmacro_free",
          walkspeed_multiplier: Number($("cfg_afk_walkspeed") ? $("cfg_afk_walkspeed").value : 1.0),
          respawn_wait_ms: Number($("cfg_afk_respawn_wait_ms") ? $("cfg_afk_respawn_wait_ms").value : 5500),
          walk_max_retries: Number($("cfg_afk_walk_retries") ? $("cfg_afk_walk_retries").value : 3),
          rejoin_grace_sec: Number($("cfg_afk_rejoin_grace") ? $("cfg_afk_rejoin_grace").value : 5.0),
          freeze_timeout_sec: Number($("cfg_afk_freeze_timeout") ? $("cfg_afk_freeze_timeout").value : 90.0),
          join_timeout_sec: Number($("cfg_afk_join_timeout") ? $("cfg_afk_join_timeout").value : 120.0),
          stella_portal_steps: parsedSteps,
        },
      };
      try {
        const res = await api("/api/config", "POST", patch);
        populateSettings(res.config);
        showToast("Đã lưu cài đặt");
      } catch (err) {
        showToast(`Lỗi lưu cấu hình: ${err.message}`, true);
      }
    });
  }

  async function applyFpsCapValue(fps) {
    if (!Number.isInteger(fps) || (fps !== 0 && (fps < 10 || fps > 240))) {
      showToast("FPS cap phải là 0 (gỡ giới hạn) hoặc số nguyên từ 10 đến 240", true);
      return;
    }
    try {
      const res = await api("/api/roblox_fps_cap", "POST", { fps });
      if ($("cfg_res_fps_cap")) $("cfg_res_fps_cap").value = res.fps;
      if (currentConfig) {
        currentConfig.resource_opt = currentConfig.resource_opt || {};
        currentConfig.resource_opt.roblox_fps_cap = res.fps;
      }
      const foundDirs = res.result && typeof res.result.found_dirs === "number" ? res.result.found_dirs : 0;
      if (res.fps === 0) {
        showToast(`Đã khôi phục FPS gốc Roblox (${foundDirs} thư mục ClientSettings)`);
      } else {
        showToast(`Đã áp dụng FPS Cap = ${res.fps} (${foundDirs} thư mục ClientSettings), khởi động lại Roblox để áp dụng`);
      }
    } catch (err) {
      showToast(`Lỗi cập nhật FPS Cap: ${err.message}`, true);
    }
  }

  if ($("btnApplyFpsCap")) {
    $("btnApplyFpsCap").addEventListener("click", async () => {
      const raw = $("cfg_res_fps_cap") ? Number($("cfg_res_fps_cap").value) : NaN;
      await applyFpsCapValue(raw);
    });
  }

  if ($("btnClearFpsCap")) {
    $("btnClearFpsCap").addEventListener("click", async () => {
      if ($("cfg_res_fps_cap")) $("cfg_res_fps_cap").value = 0;
      await applyFpsCapValue(0);
    });
  }

  if ($("btnResetDefaults")) {
    $("btnResetDefaults").addEventListener("click", async () => {
      const res = await api("/api/config", "POST", { reset: true });
      populateSettings(res.config);
      showToast("Đã khôi phục cấu hình mặc định");
    });
  }

  // Calibration canvas
  const canvas = $("calCanvas");
  const ctx2d = canvas ? canvas.getContext("2d") : null;

  function setCalMode(mode) {
    calMode = mode;
    if (mode === "point") {
      if ($("modePointBtn")) $("modePointBtn").className = "btn btn-sm btn-tab-active";
      if ($("modeCropBtn")) $("modeCropBtn").className = "btn btn-sm btn-secondary";
      if ($("pointControls")) $("pointControls").classList.remove("hidden");
      if ($("cropControls")) $("cropControls").classList.add("hidden");
    } else {
      if ($("modePointBtn")) $("modePointBtn").className = "btn btn-sm btn-secondary";
      if ($("modeCropBtn")) $("modeCropBtn").className = "btn btn-sm btn-tab-active";
      if ($("pointControls")) $("pointControls").classList.add("hidden");
      if ($("cropControls")) $("cropControls").classList.remove("hidden");
    }
    drawCanvas();
  }

  if ($("modePointBtn")) $("modePointBtn").addEventListener("click", () => setCalMode("point"));
  if ($("modeCropBtn")) $("modeCropBtn").addEventListener("click", () => setCalMode("crop"));

  function loadSnapshot() {
    const img = new Image();
    img.onload = () => {
      snapshotImg = img;
      if (canvas) {
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
      }
      drawCanvas();
      if ($("calInfo")) $("calInfo").textContent = `Snapshot ${img.naturalWidth}x${img.naturalHeight} đã sẵn sàng`;
    };
    img.onerror = () => {
      if ($("calInfo")) {
        $("calInfo").textContent = "Không chụp được Snapshot (hãy gắn cửa sổ Roblox và đảm bảo không Minimize)";
      }
    };
    img.src = `/api/snapshot.png?t=${Date.now()}`;
  }

  if ($("btnTakeSnapshot")) {
    $("btnTakeSnapshot").addEventListener("click", loadSnapshot);
  }

  function drawCanvas() {
    if (!canvas || !ctx2d) return;
    ctx2d.clearRect(0, 0, canvas.width, canvas.height);
    if (snapshotImg) {
      ctx2d.drawImage(snapshotImg, 0, 0, canvas.width, canvas.height);
    } else {
      ctx2d.fillStyle = "#0f0f10";
      ctx2d.fillRect(0, 0, canvas.width, canvas.height);
      ctx2d.fillStyle = "#85858b";
      ctx2d.font = '14px "Geist", "Inter", "Segoe UI", system-ui, sans-serif';
      ctx2d.fillText("Bấm 'Chụp ảnh Roblox' để bắt đầu hiệu chỉnh", 24, 42);
    }

    if (currentConfig && currentConfig.coords) {
      const selectedKey = $("coordSelect") ? $("coordSelect").value : "";
      Object.entries(currentConfig.coords).forEach(([k, pt]) => {
        if (!pt) return;
        const x = pt[0] * canvas.width;
        const y = pt[1] * canvas.height;
        const isSel = k === selectedKey;
        ctx2d.beginPath();
        ctx2d.arc(x, y, isSel ? 7 : 4, 0, Math.PI * 2);
        ctx2d.fillStyle = isSel ? "#4cc38a" : "#e54d2e";
        ctx2d.fill();
        if (isSel) {
          ctx2d.lineWidth = 2;
          ctx2d.strokeStyle = "#ededed";
          ctx2d.stroke();
        }
      });
    }

    if (calMode === "crop" && dragRect) {
      ctx2d.strokeStyle = "#4cc38a";
      ctx2d.lineWidth = 2;
      ctx2d.fillStyle = "rgba(76, 195, 138, 0.16)";
      const x = dragRect.rx * canvas.width;
      const y = dragRect.ry * canvas.height;
      const w = dragRect.rw * canvas.width;
      const h = dragRect.rh * canvas.height;
      ctx2d.fillRect(x, y, w, h);
      ctx2d.strokeRect(x, y, w, h);
    }
  }

  function eventToNorm(e) {
    const rect = canvas.getBoundingClientRect();
    const rx = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const ry = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    return { rx, ry };
  }

  if (canvas) {
    canvas.addEventListener("mousedown", (e) => {
      const pt = eventToNorm(e);
      if (calMode === "crop") {
        dragStart = pt;
        dragRect = null;
      }
    });

    canvas.addEventListener("mousemove", (e) => {
      if (calMode === "crop" && dragStart) {
        const pt = eventToNorm(e);
        const rx = Math.min(dragStart.rx, pt.rx);
        const ry = Math.min(dragStart.ry, pt.ry);
        const rw = Math.abs(pt.rx - dragStart.rx);
        const rh = Math.abs(pt.ry - dragStart.ry);
        dragRect = { rx, ry, rw, rh };
        drawCanvas();
      }
    });

    canvas.addEventListener("mouseup", async (e) => {
      const pt = eventToNorm(e);
      if (calMode === "point") {
        const key = $("coordSelect") ? $("coordSelect").value : "";
        if (!key) return;
        try {
          const res = await api("/api/calibrate_point", "POST", { key, rx: pt.rx, ry: pt.ry });
          populateSettings(res.config);
          if ($("calInfo")) $("calInfo").textContent = `Đã lưu ${key} = (${pt.rx.toFixed(4)}, ${pt.ry.toFixed(4)})`;
        } catch (err) {
          if ($("calInfo")) $("calInfo").textContent = `Lỗi đặt điểm: ${err.message}`;
        }
      } else if (dragStart) {
        const rx = Math.min(dragStart.rx, pt.rx);
        const ry = Math.min(dragStart.ry, pt.ry);
        const rw = Math.abs(pt.rx - dragStart.rx);
        const rh = Math.abs(pt.ry - dragStart.ry);
        dragStart = null;
        if (rw > 0.005 && rh > 0.005) {
          dragRect = { rx, ry, rw, rh };
          if ($("calInfo")) {
            $("calInfo").textContent = `Đã chọn vùng cắt (${(rw * 100).toFixed(1)}% x ${(rh * 100).toFixed(1)}%), bấm 'Lưu ảnh mẫu'`;
          }
        } else {
          dragRect = null;
        }
        drawCanvas();
      }
    });
  }

  if ($("coordSelect")) {
    $("coordSelect").addEventListener("change", drawCanvas);
  }

  if ($("btnSaveCrop")) {
    $("btnSaveCrop").addEventListener("click", async () => {
      if (!dragRect) {
        if ($("calInfo")) $("calInfo").textContent = "Hãy kéo một vùng trên ảnh trước khi lưu";
        return;
      }
      const name = $("templateSelect") ? $("templateSelect").value : "";
      try {
        const res = await api("/api/crop_template", "POST", { name, ...dragRect });
        if ($("calInfo")) $("calInfo").textContent = `Đã lưu ảnh mẫu ${res.name} (${res.size[0]}x${res.size[1]}px)`;
        await refreshStatus();
      } catch (err) {
        if ($("calInfo")) $("calInfo").textContent = `Lỗi cắt ảnh mẫu: ${err.message}`;
      }
    });
  }

  if ($("btnTestClick")) {
    $("btnTestClick").addEventListener("click", async () => {
      const key = $("coordSelect") ? $("coordSelect").value : "";
      if (!key) return;
      try {
        await api("/api/test_click", "POST", { key });
        if ($("calInfo")) $("calInfo").textContent = `Đã gửi Test Click tới ${key}`;
      } catch (err) {
        if ($("calInfo")) $("calInfo").textContent = `Test Click thất bại: ${err.message}`;
      }
    });
  }

  function showChildSessionMsg(msg, isErr = false) {
    const msgEl = $("childSessionMsg");
    if (!msgEl) return;
    msgEl.textContent = msg;
    msgEl.className = isErr ? "alert" : "toast";
  }

  async function savePrivateServerLinkIfNeeded() {
    const input = $("bgPrivateServerLink");
    if (!input) return;
    const val = input.value.trim();
    if (!currentConfig || (currentConfig.private_server_link || "") !== val) {
      const res = await api("/api/config", "POST", { private_server_link: val });
      populateSettings(res.config);
    }
  }

  if ($("bgPrivateServerLink")) {
    $("bgPrivateServerLink").addEventListener("change", async () => {
      try {
        await savePrivateServerLinkIfNeeded();
        showChildSessionMsg("Đã lưu Link Private Server");
      } catch (err) {
        showChildSessionMsg(`Lỗi lưu Link Private Server: ${err.message}`, true);
      }
    });
  }

  async function refreshBackgroundStatus() {
    try {
      const bg = await api("/api/background_status");
      if ($("bgCurrentSession")) {
        $("bgCurrentSession").textContent = bg.is_in_child_session
          ? "Child Session (Cách ly)"
          : "Console Desktop (Chính)";
      }
      if ($("bgChildEnabled")) $("bgChildEnabled").textContent = bg.child_sessions_enabled ? "Đã bật" : "Chưa bật";
      if ($("bgHostReady")) $("bgHostReady").textContent = bg.host_exe_ready ? "Sẵn sàng" : "Tự biên dịch";
      if ($("bgWorkerActive")) {
        $("bgWorkerActive").textContent = bg.bg_worker_active ? "Đang hoạt động" : "Chưa chạy";
      }
      if ($("bgRobloxReady")) {
        $("bgRobloxReady").textContent = bg.roblox_ready
          ? "Sẵn sàng (Auto-Attached)"
          : bg.bg_worker_active
            ? "Đang mở"
            : "Chưa mở";
      }

      const authBadge = $("bgAuthBadge");
      if (authBadge) {
        authBadge.replaceChildren();
        const dot = document.createElement("span");
        dot.className = "pill-dot";
        authBadge.appendChild(dot);
        if (bg.has_saved_auth) {
          authBadge.className = "pill ok";
          authBadge.appendChild(document.createTextNode(`Đã lưu DPAPI (${bg.saved_user || "Windows"})`));
        } else {
          authBadge.className = "pill missing";
          authBadge.appendChild(document.createTextNode("Chưa lưu mật khẩu"));
        }
      }

      const authDetails = $("bgAuthDetails");
      if (authDetails && !bgAuthAutoStateInitialized) {
        authDetails.open = !bg.has_saved_auth;
        bgAuthAutoStateInitialized = true;
      }

      let badgeText = "Cần Admin bật lần đầu";
      if (bg.is_in_child_session) {
        badgeText = "Đang chạy trong Child Session";
      } else if (bg.bg_worker_active && bg.roblox_ready) {
        badgeText = "Roblox ngầm đang chạy";
      } else if (bg.bg_worker_active) {
        badgeText = "Đang mở Roblox trong Child Session";
      } else if (bg.child_sessions_enabled) {
        badgeText = bg.has_saved_auth ? "Sẵn sàng chạy ngầm" : "Chưa lưu mật khẩu";
      }
      if ($("childSessionBadge")) $("childSessionBadge").textContent = badgeText;
    } catch (_) {
      // Ignore transient poll error
    }
  }

  if ($("btnSaveBgAuth")) {
    $("btnSaveBgAuth").addEventListener("click", async () => {
      const pwInput = $("bgWinPassword");
      const password = pwInput ? pwInput.value : "";
      if (!password) {
        showChildSessionMsg("Vui lòng nhập mật khẩu Windows trước khi lưu", true);
        return;
      }
      try {
        const res = await api("/api/bg_auth", "POST", { password });
        if (pwInput) pwInput.value = "";
        showChildSessionMsg(res.message || "Đã lưu mật khẩu DPAPI");
      } catch (err) {
        showChildSessionMsg(err.message, true);
      }
      await refreshBackgroundStatus();
    });
  }

  if ($("btnLaunchChildSession")) {
    $("btnLaunchChildSession").addEventListener("click", async () => {
      try {
        await savePrivateServerLinkIfNeeded();
        const res = await api("/api/launch_child_session", "POST", { width: 1920, height: 1080 });
        showChildSessionMsg(res.message || "Đã khởi chạy Roblox chạy ngầm");
      } catch (err) {
        showChildSessionMsg(err.message, true);
      }
      await refreshBackgroundStatus();
      await refreshStatus();
    });
  }

  if ($("btnStopChildSession")) {
    $("btnStopChildSession").addEventListener("click", async () => {
      try {
        const res = await api("/api/stop_child_session", "POST", {});
        showChildSessionMsg(res.message || "Đã đóng phiên Roblox chạy ngầm");
      } catch (err) {
        showChildSessionMsg(err.message, true);
      }
      await refreshBackgroundStatus();
      await refreshStatus();
    });
  }

  // Auto-update
  function scheduleUpdatePoll(delayMs) {
    if (updatePollTimer !== null) {
      clearTimeout(updatePollTimer);
      updatePollTimer = null;
    }
    updatePollTimer = setTimeout(refreshUpdateStatus, delayMs);
  }

  function waitForRestartAndReload(previousVersion) {
    isRestartingForUpdate = true;
    if (restartWatchActive) return;
    restartWatchActive = true;
    const startedAt = Date.now();
    const maxWaitMs = 45000;
    let sawDisconnect = false;

    const poll = async () => {
      if (Date.now() - startedAt > maxWaitMs) {
        restartWatchActive = false;
        return;
      }
      try {
        const s = await api("/api/status");
        if (sawDisconnect || (s && s.version && previousVersion && s.version !== previousVersion)) {
          window.location.reload();
          return;
        }
      } catch (_) {
        sawDisconnect = true;
      }
      setTimeout(poll, 1500);
    };
    setTimeout(poll, 1500);
  }

  function renderUpdateStatus(u) {
    if (!u || typeof u !== "object") return;
    latestUpdateStatus = u;

    if ($("appVersionBadge") && u.current_version) {
      const ver = String(u.current_version);
      $("appVersionBadge").textContent = ver.startsWith("v") ? ver : `v${ver}`;
    }

    const state = u.state || "idle";
    const isBusy = state === "downloading" || state === "applying";
    const pct = typeof u.progress_pct === "number" && Number.isFinite(u.progress_pct)
      ? Math.max(0, Math.min(100, u.progress_pct))
      : 0;
    const curVer = u.current_version ? `v${u.current_version}` : "hiện tại";
    const latVer = u.latest_version ? `v${u.latest_version}` : "mới";

    const statusEl = $("updateSettingsStatus");
    if (statusEl) {
      if (state === "checking") {
        statusEl.textContent = "Đang kiểm tra bản cập nhật trên GitHub...";
      } else if (state === "up_to_date") {
        statusEl.textContent = `Đang ở phiên bản mới nhất (${curVer})`;
      } else if (state === "update_available") {
        statusEl.textContent = u.can_self_update
          ? `Có bản mới ${latVer} (đang dùng ${curVer})`
          : `Có bản mới ${latVer} (chỉ tự cập nhật được khi chạy bản .exe)`;
      } else if (state === "downloading") {
        statusEl.textContent = `Đang tải bản cập nhật ${latVer}: ${pct.toFixed(0)}%`;
      } else if (state === "applying") {
        statusEl.textContent = "Đang cài đặt bản mới & khởi động lại CPMacro...";
      } else if (state === "error") {
        statusEl.textContent = `Lỗi cập nhật: ${u.error || "Không rõ nguyên nhân"}`;
      } else {
        statusEl.textContent = "Chưa kiểm tra cập nhật";
      }
    }

    const btnCheck = $("btnCheckUpdate");
    if (btnCheck) {
      btnCheck.disabled = state === "checking" || isBusy;
    }

    const btnApply = $("btnApplyUpdate");
    if (btnApply) {
      const showApply = !!u.has_update || isBusy;
      btnApply.classList.toggle("hidden", !showApply);
      btnApply.disabled = !u.can_self_update || isBusy;
      btnApply.title = u.can_self_update ? "" : "Chỉ hỗ trợ tự cập nhật khi chạy từ file CPMacro.exe";
      if (state === "downloading") btnApply.textContent = "Đang tải...";
      else if (state === "applying") btnApply.textContent = "Đang cập nhật...";
      else btnApply.textContent = "Cập nhật ngay";
    }

    const banner = $("updateBanner");
    if (banner) {
      const isDismissed = !!(u.latest_version && dismissedUpdateVersion === u.latest_version);
      const shouldShowBanner =
        isBusy ||
        (!isDismissed && !!u.has_update && (state === "update_available" || state === "error"));
      banner.classList.toggle("hidden", !shouldShowBanner);

      const bannerText = $("updateBannerText");
      if (bannerText) {
        if (state === "downloading") {
          bannerText.textContent = `Đang tải CPMacro ${latVer} (${pct.toFixed(0)}%)...`;
        } else if (state === "applying") {
          bannerText.textContent = "Đang cài đặt bản mới & khởi động lại CPMacro...";
        } else if (state === "error") {
          bannerText.textContent = `Cập nhật ${latVer} thất bại: ${u.error || "Không rõ nguyên nhân"}`;
        } else if (u.has_update) {
          bannerText.textContent = u.can_self_update
            ? `Đã có phiên bản mới CPMacro ${latVer} (hiện tại ${curVer}).`
            : `Đã có phiên bản mới CPMacro ${latVer} (chạy từ source không hỗ trợ tự cập nhật .exe).`;
        }
      }

      const progressWrap = $("updateProgressWrap");
      const progressBar = $("updateProgressBar");
      if (progressWrap) {
        progressWrap.classList.toggle("hidden", state !== "downloading");
      }
      if (progressBar) {
        progressBar.style.width = `${pct}%`;
      }

      const btnBannerApply = $("btnBannerApplyUpdate");
      if (btnBannerApply) {
        btnBannerApply.disabled = !u.can_self_update || isBusy;
        btnBannerApply.title = u.can_self_update ? "" : "Chỉ hỗ trợ tự cập nhật khi chạy từ file CPMacro.exe";
        if (state === "downloading") btnBannerApply.textContent = "Đang tải...";
        else if (state === "applying") btnBannerApply.textContent = "Đang cập nhật...";
        else btnBannerApply.textContent = "Cập nhật ngay";
      }

      const linkRelease = $("linkBannerRelease");
      if (linkRelease) {
        if (typeof u.release_url === "string" && /^https:\/\//i.test(u.release_url)) {
          linkRelease.href = u.release_url;
          linkRelease.classList.remove("hidden");
        } else {
          linkRelease.href = "#";
          linkRelease.classList.add("hidden");
        }
      }

      const btnDismiss = $("btnBannerDismiss");
      if (btnDismiss) {
        btnDismiss.classList.toggle("hidden", isBusy);
      }
    }

    if (state === "applying") {
      waitForRestartAndReload(u.current_version || "");
    } else if (state === "downloading") {
      scheduleUpdatePoll(500);
    }
  }

  async function refreshUpdateStatus() {
    try {
      const u = await api("/api/update/status");
      renderUpdateStatus(u);
    } catch (_) {
      // Ignore transient poll error
    }
  }

  async function triggerCheckUpdate() {
    dismissedUpdateVersion = null;
    if ($("btnCheckUpdate")) $("btnCheckUpdate").disabled = true;
    if ($("updateSettingsStatus")) {
      $("updateSettingsStatus").textContent = "Đang kiểm tra bản cập nhật trên GitHub...";
    }
    try {
      const u = await api("/api/update/check", "POST", {});
      renderUpdateStatus(u);
    } catch (err) {
      if ($("updateSettingsStatus")) {
        $("updateSettingsStatus").textContent = `Lỗi kiểm tra cập nhật: ${err.message}`;
      }
      if ($("btnCheckUpdate")) $("btnCheckUpdate").disabled = false;
    }
  }

  async function triggerApplyUpdate() {
    try {
      const res = await api("/api/update/apply", "POST", {});
      if (res && res.status) {
        renderUpdateStatus(res.status);
      }
      if (res && res.ok === false) {
        const msg = res.error || res.message || "Không thể bắt đầu cập nhật";
        if ($("updateSettingsStatus")) $("updateSettingsStatus").textContent = `Lỗi cập nhật: ${msg}`;
        if ($("updateBannerText")) $("updateBannerText").textContent = `Lỗi cập nhật: ${msg}`;
      }
    } catch (err) {
      const msg = `Lỗi cập nhật: ${err.message}`;
      if ($("updateSettingsStatus")) $("updateSettingsStatus").textContent = msg;
      if ($("updateBannerText")) $("updateBannerText").textContent = msg;
    }
  }

  if ($("btnCheckUpdate")) {
    $("btnCheckUpdate").addEventListener("click", triggerCheckUpdate);
  }
  if ($("btnApplyUpdate")) {
    $("btnApplyUpdate").addEventListener("click", triggerApplyUpdate);
  }
  if ($("btnBannerApplyUpdate")) {
    $("btnBannerApplyUpdate").addEventListener("click", triggerApplyUpdate);
  }
  if ($("btnBannerDismiss")) {
    $("btnBannerDismiss").addEventListener("click", () => {
      if (latestUpdateStatus && latestUpdateStatus.latest_version) {
        dismissedUpdateVersion = latestUpdateStatus.latest_version;
      }
      if ($("updateBanner")) $("updateBanner").classList.add("hidden");
    });
  }

  // Boot + adaptive polling
  let pollTimer = null;
  let pollInFlight = false;
  let appEventsSource = null;
  let isRestartingForUpdate = false;
  let closingBeaconSent = false;

  function connectAppEvents() {
    if (typeof EventSource === "undefined") return;
    if (appEventsSource) {
      try {
        appEventsSource.close();
      } catch (_) {}
      appEventsSource = null;
    }
    try {
      appEventsSource = new EventSource("/api/app/events");
    } catch (_) {
      appEventsSource = null;
    }
  }

  function handleAppUnload() {
    if (appEventsSource) {
      try {
        appEventsSource.close();
      } catch (_) {}
      appEventsSource = null;
    }
    if (!isRestartingForUpdate && !closingBeaconSent && navigator.sendBeacon) {
      closingBeaconSent = true;
      try {
        navigator.sendBeacon("/api/app/closing");
      } catch (_) {}
    }
  }

  window.addEventListener("pagehide", handleAppUnload);
  window.addEventListener("beforeunload", handleAppUnload);

  async function runPollCycle() {
    if (pollInFlight) return;
    pollInFlight = true;
    try {
      await Promise.all([refreshStatus(), refreshBackgroundStatus()]);
    } finally {
      pollInFlight = false;
      scheduleNextPoll(document.hidden ? 4000 : 1000);
    }
  }

  function scheduleNextPoll(delayMs) {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    pollTimer = setTimeout(runPollCycle, delayMs);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      scheduleNextPoll(0);
    }
  });

  connectAppEvents();
  refreshWindows();
  loadConfig();
  runPollCycle();
  setTimeout(refreshUpdateStatus, 2500);
})();
