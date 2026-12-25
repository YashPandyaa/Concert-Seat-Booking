(function () {
  "use strict";

  const isAuthenticated = document.body.dataset.authenticated === "true";
  const seatGridEl = document.getElementById("seat-grid");
  const seatPreviewEl = document.getElementById("seat-preview");
  const rowFiltersEl = document.getElementById("row-filters");
  const priceFilterEl = document.getElementById("price-filter");
  const clearFiltersBtn = document.getElementById("clear-filters-btn");
  const clearSelectionBtn = document.getElementById("clear-selection-btn");
  const statTotalEl = document.getElementById("stat-total");
  const statFreeEl = document.getElementById("stat-free");
  const statHeldEl = document.getElementById("stat-held");
  const statSoldEl = document.getElementById("stat-sold");
  const statMinPriceEl = document.getElementById("stat-min-price");
  const statPills = document.querySelectorAll(".stat-pill[data-status-filter]");
  const selectedListEl = document.getElementById("selected-list");
  const viewerInfoEl = document.getElementById("viewer-info");
  const suggestionsBoxEl = document.getElementById("suggestions-box");
  const suggestionsListEl = document.getElementById("suggestions-list");
  const selectSuggestedBtn = document.getElementById("select-suggested-btn");
  const waitlistBoxEl = document.getElementById("waitlist-box");
  const waitlistTextEl = document.getElementById("waitlist-text");
  const joinWaitlistBtn = document.getElementById("join-waitlist-btn");
  const dismissWaitlistBtn = document.getElementById("dismiss-waitlist-btn");
  const maxSeatsEl = document.getElementById("max-seats");
  const activeHoldBlockEl = document.getElementById("active-hold-block");
  const heldListEl = document.getElementById("held-list");
  const idleCountdownRowEl = document.getElementById("idle-countdown-row");
  const countdownEl = document.getElementById("countdown");
  const countdownBarEl = document.getElementById("countdown-bar");
  const totalLabelEl = document.getElementById("total-label");
  const totalPriceEl = document.getElementById("total-price");
  const holdBtn = document.getElementById("hold-btn");
  const payBtn = document.getElementById("pay-btn");
  const refreshBtn = document.getElementById("refresh-btn");
  const messageEl = document.getElementById("message");
  const bookingsAreaEl = document.getElementById("bookings-area");
  const syncStatusEl = document.getElementById("sync-status");

  const POLL_INTERVAL_MS = 3000;

  let seats = [];
  let maxSeats = 6;
  let holdDurationMinutes = 5;
  let selectedIds = new Set();
  let suggestedSeats = [];
  let waitlistCandidate = null;
  let statusFilter = "all";
  let rowFilter = "all";
  let priceFilter = "all";
  let knownRowsKey = "";
  let hoveredSeatId = null;
  let serverTimeOffsetMs = 0;
  let activeHoldKey = null;
  let activeHoldIdempotencyKey = null;
  let earliestHoldExpiryMs = null;
  let hadActiveHold = false;
  let isRequestInFlight = false;
  let isRefreshing = false;
  let timerInterval = null;
  let pollInterval = null;

  function getCookie(name) {
    const parts = document.cookie ? document.cookie.split(";") : [];
    for (const part of parts) {
      const trimmed = part.trim();
      if (trimmed.startsWith(name + "=")) {
        return decodeURIComponent(trimmed.slice(name.length + 1));
      }
    }
    return "";
  }

  function showMessage(text, kind) {
    messageEl.textContent = text;
    messageEl.className = "toast " + kind;
  }

  function formatMoney(amount) {
    return "$" + Number(amount).toFixed(2);
  }

  function viewerLabel(count) {
    return count === 1 ? "1 person viewing" : count + " people viewing";
  }

  function generateIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return "pay-" + window.crypto.randomUUID();
    }
    return "pay-" + Date.now() + "-" + Math.random().toString(16).slice(2);
  }

  function formatRemaining(ms) {
    const totalSeconds = Math.max(0, Math.floor(ms / 1000));
    const minutes = String(Math.floor(totalSeconds / 60)).padStart(2, "0");
    const seconds = String(totalSeconds % 60).padStart(2, "0");
    return minutes + ":" + seconds;
  }

  function matchesFilters(seat) {
    if (statusFilter !== "all" && seat.status !== statusFilter) return false;
    if (rowFilter !== "all" && seat.row !== rowFilter) return false;
    const price = Number(seat.price);
    if (priceFilter === "80" && price > 80) return false;
    if (priceFilter === "120" && price > 120) return false;
    if (priceFilter === "150" && price < 100) return false;
    return true;
  }

  function hasActiveFilter() {
    return statusFilter !== "all" || rowFilter !== "all" || priceFilter !== "all";
  }

  function updateStats() {
    const freeSeats = seats.filter((s) => s.status === "free");
    const heldCount = seats.filter((s) => s.status === "held").length;
    const soldCount = seats.filter((s) => s.status === "sold").length;
    statTotalEl.textContent = String(seats.length);
    statFreeEl.textContent = String(freeSeats.length);
    statHeldEl.textContent = String(heldCount);
    statSoldEl.textContent = String(soldCount);

    if (freeSeats.length > 0) {
      const minPrice = Math.min(...freeSeats.map((s) => Number(s.price)));
      statMinPriceEl.textContent = "$" + minPrice.toFixed(0);
    } else {
      statMinPriceEl.textContent = "—";
    }

    for (const pill of statPills) {
      pill.classList.toggle("active", pill.dataset.statusFilter === statusFilter);
    }
    clearFiltersBtn.classList.toggle("hidden", !hasActiveFilter());
  }

  function renderRowFilterButtons() {
    const rows = Array.from(new Set(seats.map((s) => s.row))).sort();
    const newKey = rows.join(",");
    if (newKey !== knownRowsKey) {
      knownRowsKey = newKey;
      rowFiltersEl.innerHTML = "";
      const allBtn = document.createElement("button");
      allBtn.type = "button";
      allBtn.className = "filter-chip";
      allBtn.dataset.row = "all";
      allBtn.textContent = "All rows";
      allBtn.addEventListener("click", () => {
        rowFilter = "all";
        renderSeats();
      });
      rowFiltersEl.appendChild(allBtn);

      for (const row of rows) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "filter-chip";
        btn.dataset.row = row;
        btn.textContent = "Row " + row;
        btn.addEventListener("click", () => {
          rowFilter = rowFilter === row ? "all" : row;
          renderSeats();
        });
        rowFiltersEl.appendChild(btn);
      }
    }

    for (const btn of rowFiltersEl.querySelectorAll(".filter-chip")) {
      btn.classList.toggle("active", btn.dataset.row === rowFilter);
    }
  }

  function renderSeatPreview(seat) {
    seatPreviewEl.innerHTML = "";
    if (!seat) {
      const span = document.createElement("span");
      span.className = "muted";
      span.textContent = "Hover or focus any seat to see price, live viewers, and status.";
      seatPreviewEl.appendChild(span);
      return;
    }

    const main = document.createElement("span");
    main.className = "preview-main";
    main.textContent = "Seat " + seat.code + " · " + formatMoney(seat.price);

    const badge = document.createElement("span");
    badge.className = "status-badge";
    if (seat.status === "sold") {
      badge.classList.add("failed");
      badge.textContent = seat.sold_to_me ? "Sold to you" : "Sold";
    } else if (seat.offered_to_me) {
      badge.classList.add("offered");
      badge.textContent = "Offered to you";
    } else if (seat.status === "held" && seat.held_by_me) {
      badge.classList.add("waiting");
      badge.textContent = "Held by you";
    } else if (seat.status === "held") {
      badge.classList.add("pending");
      badge.textContent = "Held";
    } else if (selectedIds.has(seat.id)) {
      badge.classList.add("offered");
      badge.textContent = "Selected";
    } else {
      badge.classList.add("paid");
      badge.textContent = "Free";
    }
    main.appendChild(badge);
    seatPreviewEl.appendChild(main);

    const metaParts = [];
    if (seat.viewer_count > 0) metaParts.push(viewerLabel(seat.viewer_count));
    if (seat.waitlist_count > 0) metaParts.push(seat.waitlist_count + " on waitlist");

    if (!isAuthenticated) {
      metaParts.push("Log in to book");
    } else if (seat.status === "sold") {
      metaParts.push("Unavailable");
    } else if (seat.offered_to_me) {
      metaParts.push("Click to claim");
    } else if (seat.status === "held" && seat.held_by_me) {
      metaParts.push("Complete payment in summary");
    } else if (seat.status === "held") {
      metaParts.push(seat.on_my_waitlist ? "Already on waitlist" : "Click to join waitlist");
    } else if (selectedIds.has(seat.id)) {
      metaParts.push("Click to remove");
    } else {
      metaParts.push("Click to select");
    }

    const meta = document.createElement("span");
    meta.className = "preview-meta";
    meta.textContent = metaParts.join(" · ");
    seatPreviewEl.appendChild(meta);
  }

  function setBusy(busy, labelTarget) {
    isRequestInFlight = busy;
    refreshBtn.disabled = busy;
    if (selectSuggestedBtn) selectSuggestedBtn.disabled = busy;
    if (joinWaitlistBtn) joinWaitlistBtn.disabled = busy;
    if (clearSelectionBtn) clearSelectionBtn.disabled = busy;
    if (busy) {
      holdBtn.disabled = true;
      payBtn.disabled = true;
      if (labelTarget === "hold") holdBtn.textContent = "Holding…";
      if (labelTarget === "pay") payBtn.textContent = "Processing payment…";
    } else {
      holdBtn.textContent = "Hold Seats";
      payBtn.textContent = "Pay for Held Seats";
      updateSummary();
    }
  }

  function renderChips(container, list, className, emptyText, removable) {
    container.innerHTML = "";
    if (!list.length) {
      const span = document.createElement("span");
      span.className = "muted";
      span.textContent = emptyText;
      container.appendChild(span);
      return;
    }
    for (const seat of list) {
      const chip = document.createElement("span");
      chip.className = "chip" + (className ? " " + className : "");
      chip.appendChild(document.createTextNode(seat.code + " · " + formatMoney(seat.price)));

      if (removable && !isRequestInFlight) {
        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "chip-remove";
        removeBtn.setAttribute("aria-label", "Remove seat " + seat.code);
        removeBtn.textContent = "×";
        removeBtn.addEventListener("click", () => toggleSeat(seat.id));
        chip.appendChild(removeBtn);
      }

      container.appendChild(chip);
    }
  }

  function renderSuggestions() {
    if (!suggestedSeats.length) {
      suggestionsBoxEl.classList.add("hidden");
      suggestionsListEl.innerHTML = "";
      return;
    }
    suggestionsBoxEl.classList.remove("hidden");
    renderChips(suggestionsListEl, suggestedSeats, "", "", false);
  }

  function renderWaitlistPrompt() {
    if (!waitlistCandidate) {
      waitlistBoxEl.classList.add("hidden");
      return;
    }
    const latest = seats.find((s) => s.id === waitlistCandidate.id);
    if (!latest || latest.status !== "held" || latest.held_by_me || latest.offered_to_me) {
      waitlistCandidate = null;
      waitlistBoxEl.classList.add("hidden");
      return;
    }
    waitlistBoxEl.classList.remove("hidden");
    if (latest.on_my_waitlist) {
      waitlistTextEl.textContent = "You are already on the waitlist for " + latest.code + ".";
      joinWaitlistBtn.disabled = true;
    } else {
      const queueNote = latest.waitlist_count
        ? " (" + latest.waitlist_count + " waiting)"
        : "";
      waitlistTextEl.textContent =
        "Seat " + latest.code + " is currently held" + queueNote + ". Join the waitlist for a chance to claim it if the hold expires.";
      joinWaitlistBtn.disabled = !isAuthenticated || isRequestInFlight;
    }
  }

  function updateSummary() {
    maxSeatsEl.textContent = String(maxSeats);

    const selectedSeats = seats.filter((s) => selectedIds.has(s.id));
    const myHeldSeats = seats.filter((s) => s.held_by_me);

    clearSelectionBtn.classList.toggle("hidden", selectedSeats.length === 0 || !isAuthenticated);
    renderChips(selectedListEl, selectedSeats, "", "No seats selected", true);

    const viewed = selectedSeats.filter((s) => s.viewer_count > 0);
    if (viewed.length > 0) {
      viewerInfoEl.textContent = viewed
        .map((s) => viewerLabel(s.viewer_count) + " " + s.code)
        .join(" · ");
      viewerInfoEl.classList.remove("hidden");
    } else {
      viewerInfoEl.textContent = "";
      viewerInfoEl.classList.add("hidden");
    }

    renderSuggestions();
    renderWaitlistPrompt();

    if (myHeldSeats.length > 0) {
      const newKey = myHeldSeats.map((s) => s.id).sort((a, b) => a - b).join(",");
      if (newKey !== activeHoldKey) {
        activeHoldKey = newKey;
        activeHoldIdempotencyKey = generateIdempotencyKey();
      }
      earliestHoldExpiryMs = Math.min(
        ...myHeldSeats.map((s) => Date.parse(s.held_until))
      );
      hadActiveHold = true;

      activeHoldBlockEl.classList.remove("hidden");
      idleCountdownRowEl.classList.add("hidden");
      renderChips(heldListEl, myHeldSeats, "held-chip", "", false);
      updateCountdownDisplay();
    } else {
      activeHoldBlockEl.classList.add("hidden");
      idleCountdownRowEl.classList.remove("hidden");
      countdownEl.textContent = "--:--";
      countdownEl.classList.remove("urgent");
      countdownBarEl.style.width = "0%";
      countdownBarEl.classList.remove("urgent");
      activeHoldKey = null;
      activeHoldIdempotencyKey = null;
      earliestHoldExpiryMs = null;
    }

    if (selectedSeats.length > 0) {
      const total = selectedSeats.reduce((sum, s) => sum + Number(s.price), 0);
      totalLabelEl.textContent = "Selected total";
      totalPriceEl.textContent = formatMoney(total);
    } else if (myHeldSeats.length > 0) {
      const total = myHeldSeats.reduce((sum, s) => sum + Number(s.price), 0);
      totalLabelEl.textContent = "Held seats total";
      totalPriceEl.textContent = formatMoney(total);
    } else {
      totalLabelEl.textContent = "Estimated total";
      totalPriceEl.textContent = "$0.00";
    }

    if (!isRequestInFlight) {
      holdBtn.disabled = !isAuthenticated || selectedIds.size === 0;
      payBtn.disabled = !isAuthenticated || myHeldSeats.length === 0;
    }
  }

  function renderSeats() {
    updateStats();
    renderRowFilterButtons();

    const rows = {};
    for (const seat of seats) {
      if (!rows[seat.row]) rows[seat.row] = [];
      rows[seat.row].push(seat);
    }

    seatGridEl.innerHTML = "";
    for (const rowKey of Object.keys(rows).sort()) {
      const rowSeats = rows[rowKey];
      const rowDiv = document.createElement("div");
      rowDiv.className = "seat-row";

      const leftLabel = document.createElement("span");
      leftLabel.className = "row-label";
      leftLabel.textContent = rowKey;
      rowDiv.appendChild(leftLabel);

      for (const seat of rowSeats) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "seat";
        if (!matchesFilters(seat)) {
          btn.classList.add("dimmed");
        }
        btn.setAttribute("aria-label", "Seat " + seat.code + " " + formatMoney(seat.price));

        const viewerSuffix = seat.viewer_count > 0
          ? " · " + viewerLabel(seat.viewer_count)
          : "";

        btn.addEventListener("mouseenter", () => {
          hoveredSeatId = seat.id;
          renderSeatPreview(seat);
        });
        btn.addEventListener("focus", () => {
          hoveredSeatId = seat.id;
          renderSeatPreview(seat);
        });
        btn.addEventListener("mouseleave", () => {
          hoveredSeatId = null;
          renderSeatPreview(null);
        });

        if (seat.status === "sold") {
          btn.classList.add("sold");
          btn.disabled = true;
          btn.title = seat.code + " — Sold";
        } else if (seat.status === "held" && seat.held_by_me) {
          btn.classList.add("held-mine");
          btn.disabled = true;
          btn.title = seat.code + " — Held by you";
        } else if (seat.offered_to_me) {
          btn.classList.add("offered-mine");
          btn.disabled = !isAuthenticated || isRequestInFlight;
          btn.title = seat.code + " — Offered to you from waitlist (click to claim)";
          btn.addEventListener("click", () => claimOfferedSeat(seat.id));
        } else if (seat.status === "held") {
          btn.classList.add("held");
          btn.disabled = !isAuthenticated || isRequestInFlight;
          const waitSuffix = seat.waitlist_count > 0
            ? " · " + seat.waitlist_count + " waiting"
            : "";
          btn.title = seat.code + " — Held by another user (click to join waitlist)" + waitSuffix + viewerSuffix;
          btn.addEventListener("click", () => {
            waitlistCandidate = seat;
            renderWaitlistPrompt();
            renderSeatPreview(seat);
          });
        } else {
          const isSelected = selectedIds.has(seat.id);
          btn.classList.add(isSelected ? "selected" : "free");
          btn.setAttribute("aria-pressed", isSelected ? "true" : "false");
          btn.disabled = !isAuthenticated || isRequestInFlight;
          btn.title = seat.code + " — " + formatMoney(seat.price) + viewerSuffix;
          btn.addEventListener("click", () => toggleSeat(seat.id));
        }

        btn.textContent = seat.code;
        rowDiv.appendChild(btn);
      }

      const priceLabel = document.createElement("span");
      priceLabel.className = "row-price";
      priceLabel.textContent = formatMoney(rowSeats[0].price).replace(".00", "");
      rowDiv.appendChild(priceLabel);

      seatGridEl.appendChild(rowDiv);
    }

    if (hoveredSeatId !== null) {
      const latestHovered = seats.find((s) => s.id === hoveredSeatId);
      renderSeatPreview(latestHovered || null);
    }

    updateSummary();
  }

  async function sendViewingHeartbeat() {
    if (!isAuthenticated) return;
    try {
      await fetch("/api/seats/viewing/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({ seat_ids: Array.from(selectedIds) }),
      });
    } catch (_err) {
      // Viewer heartbeats are strictly informational; ignore transient failures.
    }
  }

  function toggleSeat(seatId) {
    if (isRequestInFlight) return;
    waitlistCandidate = null;
    if (selectedIds.has(seatId)) {
      selectedIds.delete(seatId);
    } else {
      if (selectedIds.size >= maxSeats) {
        showMessage("You can select up to " + maxSeats + " seats per hold.", "error");
        return;
      }
      selectedIds.add(seatId);
    }
    renderSeats();
    sendViewingHeartbeat();
  }

  function clearSelection() {
    if (isRequestInFlight || selectedIds.size === 0) return;
    selectedIds.clear();
    renderSeats();
    sendViewingHeartbeat();
  }

  function selectSuggested() {
    if (isRequestInFlight || !suggestedSeats.length) return;
    for (const seat of suggestedSeats) {
      if (selectedIds.size >= maxSeats) break;
      const latest = seats.find((s) => s.id === seat.id);
      if (!latest || (latest.status === "free" && !latest.offered_to_other)) {
        selectedIds.add(seat.id);
      }
    }
    suggestedSeats = [];
    renderSeats();
    sendViewingHeartbeat();
    showMessage("Suggested seats selected. Click Hold Seats to reserve them.", "info");
  }

  function updateCountdownDisplay() {
    if (earliestHoldExpiryMs === null) {
      countdownEl.textContent = "--:--";
      countdownEl.classList.remove("urgent");
      countdownBarEl.style.width = "0%";
      countdownBarEl.classList.remove("urgent");
      return;
    }
    const nowServerMs = Date.now() + serverTimeOffsetMs;
    const remainingMs = Math.max(0, earliestHoldExpiryMs - nowServerMs);
    const totalHoldMs = Math.max(1, holdDurationMinutes * 60 * 1000);
    const pct = Math.min(100, (remainingMs / totalHoldMs) * 100);

    countdownEl.textContent = formatRemaining(remainingMs);
    countdownBarEl.style.width = pct.toFixed(1) + "%";

    const isUrgent = remainingMs <= 60000;
    countdownEl.classList.toggle("urgent", isUrgent);
    countdownBarEl.classList.toggle("urgent", isUrgent);
  }

  function startCountdown() {
    if (timerInterval) clearInterval(timerInterval);
    timerInterval = setInterval(() => {
      if (earliestHoldExpiryMs === null) return;
      const nowServerMs = Date.now() + serverTimeOffsetMs;
      const remainingMs = earliestHoldExpiryMs - nowServerMs;
      updateCountdownDisplay();
      if (remainingMs <= 0) {
        earliestHoldExpiryMs = null;
        hadActiveHold = false;
        showMessage("Your hold expired. Seats have been released.", "error");
        refreshAll(false);
      }
    }, 1000);
  }

  function startPolling() {
    if (pollInterval) clearInterval(pollInterval);
    pollInterval = setInterval(() => {
      if (!isRequestInFlight && !isRefreshing && !document.hidden) {
        if (isAuthenticated && selectedIds.size > 0) {
          sendViewingHeartbeat();
        }
        refreshAll(true);
      }
    }, POLL_INTERVAL_MS);
  }

  async function loadSeats(isAutoPoll, preserveMessage) {
    const resp = await fetch("/api/seats/", { credentials: "same-origin" });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || "Failed to load seats.");
    }

    const previousHeldCount = seats.filter((s) => s.held_by_me).length;
    seats = data.seats;
    maxSeats = data.max_seats_per_hold || 6;
    holdDurationMinutes = data.hold_duration_minutes || 5;
    serverTimeOffsetMs = Date.parse(data.server_time) - Date.now();

    const removedCodes = [];
    for (const id of Array.from(selectedIds)) {
      const seat = seats.find((s) => s.id === id);
      if (!seat || (seat.status !== "free" && !seat.offered_to_me)) {
        if (seat) removedCodes.push(seat.code);
        selectedIds.delete(id);
      }
    }

    if (removedCodes.length > 0 && isAutoPoll && !preserveMessage) {
      showMessage(
        "Removed unavailable seat(s) from your selection: " + removedCodes.join(", ") + ".",
        "error"
      );
    }

    if (suggestedSeats.length > 0) {
      suggestedSeats = suggestedSeats.filter((s) => {
        const latest = seats.find((item) => item.id === s.id);
        return latest && latest.status === "free";
      });
    }

    const currentHeldCount = seats.filter((s) => s.held_by_me).length;
    if (isAutoPoll && !preserveMessage && hadActiveHold && previousHeldCount > 0 && currentHeldCount === 0) {
      hadActiveHold = false;
      showMessage("Your hold expired. Seats have been released.", "error");
    }

    if (syncStatusEl) {
      syncStatusEl.textContent = "Live · updated " + new Date().toLocaleTimeString();
    }

    renderSeats();
  }

  async function loadBookings() {
    if (!isAuthenticated) return;
    const resp = await fetch("/api/my-bookings/", { credentials: "same-origin" });
    const data = await resp.json();
    if (!resp.ok) {
      bookingsAreaEl.textContent = data.error || "Could not load bookings.";
      return;
    }

    bookingsAreaEl.innerHTML = "";

    const holdsHeading = document.createElement("h3");
    holdsHeading.className = "bookings-subheading";
    holdsHeading.textContent = "Active Holds";
    bookingsAreaEl.appendChild(holdsHeading);

    if (data.active_holds.length === 0) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No active holds right now.";
      bookingsAreaEl.appendChild(p);
    } else {
      const wrap = document.createElement("div");
      wrap.className = "seat-chips";
      for (const h of data.active_holds) {
        const chip = document.createElement("span");
        chip.className = "chip held-chip";
        chip.textContent = h.code + " · " + formatMoney(h.price);
        wrap.appendChild(chip);
      }
      bookingsAreaEl.appendChild(wrap);
    }

    const waitlistHeading = document.createElement("h3");
    waitlistHeading.className = "bookings-subheading";
    waitlistHeading.textContent = "Waitlist & Offers";
    bookingsAreaEl.appendChild(waitlistHeading);

    const waitlist = data.waitlist || [];
    if (waitlist.length === 0) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "You are not on any waitlists.";
      bookingsAreaEl.appendChild(p);
    } else {
      const tableWrap = document.createElement("div");
      tableWrap.className = "table-wrap";
      const table = document.createElement("table");
      const thead = document.createElement("thead");
      thead.innerHTML = "<tr><th>Seat</th><th>Status</th><th>Queue / Expires</th><th>Action</th></tr>";
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      for (const item of waitlist) {
        const tr = document.createElement("tr");

        const seatTd = document.createElement("td");
        seatTd.textContent = item.seat_code + " (" + formatMoney(item.price) + ")";
        tr.appendChild(seatTd);

        const statusTd = document.createElement("td");
        const badge = document.createElement("span");
        badge.className = "status-badge " + item.status;
        badge.textContent = item.status;
        statusTd.appendChild(badge);
        tr.appendChild(statusTd);

        const detailTd = document.createElement("td");
        if (item.status === "offered" && item.offer_expires_at) {
          const remaining = Date.parse(item.offer_expires_at) - (Date.now() + serverTimeOffsetMs);
          detailTd.textContent = "Claim within " + formatRemaining(remaining);
        } else {
          detailTd.textContent = "Position #" + (item.position || 1);
        }
        tr.appendChild(detailTd);

        const actionTd = document.createElement("td");
        const actions = document.createElement("div");
        actions.className = "inline-actions";
        if (item.status === "offered") {
          const claimBtn = document.createElement("button");
          claimBtn.type = "button";
          claimBtn.className = "btn btn-primary btn-sm";
          claimBtn.textContent = "Claim Seat";
          claimBtn.disabled = isRequestInFlight;
          claimBtn.addEventListener("click", () => claimOfferedSeat(item.seat_id));
          actions.appendChild(claimBtn);
        }
        const leaveBtn = document.createElement("button");
        leaveBtn.type = "button";
        leaveBtn.className = "btn btn-outline btn-sm";
        leaveBtn.textContent = "Leave";
        leaveBtn.disabled = isRequestInFlight;
        leaveBtn.addEventListener("click", () => leaveWaitlistForSeat(item.seat_id));
        actions.appendChild(leaveBtn);

        actionTd.appendChild(actions);
        tr.appendChild(actionTd);
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      tableWrap.appendChild(table);
      bookingsAreaEl.appendChild(tableWrap);
    }

    const ordersHeading = document.createElement("h3");
    ordersHeading.className = "bookings-subheading";
    ordersHeading.textContent = "Order History";
    bookingsAreaEl.appendChild(ordersHeading);

    if (data.orders.length === 0) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No completed orders yet.";
      bookingsAreaEl.appendChild(p);
      return;
    }

    const tableWrap = document.createElement("div");
    tableWrap.className = "table-wrap";
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    thead.innerHTML =
      "<tr><th>Order</th><th>Seats</th><th>Total</th><th>Status</th><th>Reference</th></tr>";
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const order of data.orders) {
      const tr = document.createElement("tr");

      const idTd = document.createElement("td");
      idTd.textContent = "#" + order.order_id;
      tr.appendChild(idTd);

      const seatsTd = document.createElement("td");
      seatsTd.textContent = order.seat_codes.join(", ");
      tr.appendChild(seatsTd);

      const totalTd = document.createElement("td");
      totalTd.textContent = formatMoney(order.total_amount);
      tr.appendChild(totalTd);

      const statusTd = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "status-badge " + order.status;
      badge.textContent = order.status;
      statusTd.appendChild(badge);
      tr.appendChild(statusTd);

      const refTd = document.createElement("td");
      refTd.className = "mono";
      refTd.textContent = order.payment_ref || order.refund_ref || "—";
      tr.appendChild(refTd);

      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    bookingsAreaEl.appendChild(tableWrap);
  }

  async function refreshAll(isAutoPoll, preserveMessage) {
    if (isRefreshing) return;
    isRefreshing = true;
    try {
      await loadSeats(Boolean(isAutoPoll), Boolean(preserveMessage));
      await loadBookings();
    } catch (err) {
      if (!isAutoPoll && !preserveMessage) {
        showMessage(err.message, "error");
      }
    } finally {
      isRefreshing = false;
    }
  }

  async function holdSelected() {
    if (isRequestInFlight || selectedIds.size === 0) return;
    setBusy(true, "hold");
    renderSeats();
    try {
      const resp = await fetch("/api/hold/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({ seat_ids: Array.from(selectedIds) }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        if (resp.status === 409) {
          if (Array.isArray(data.unavailable_seat_ids)) {
            for (const takenId of data.unavailable_seat_ids) {
              selectedIds.delete(takenId);
            }
          }
          suggestedSeats = Array.isArray(data.suggested_seats) ? data.suggested_seats : [];
        }
        showMessage(data.error || "Could not hold selected seats.", "error");
      } else {
        selectedIds.clear();
        suggestedSeats = [];
        activeHoldKey = null;
        activeHoldIdempotencyKey = null;
        hadActiveHold = true;
        sendViewingHeartbeat();
        showMessage(
          "Held " + data.seat_codes.join(", ") + " for 5 minutes. Complete payment before the timer ends.",
          "success"
        );
      }
    } catch (_err) {
      showMessage("Network error while holding seats. Please try again.", "error");
    } finally {
      setBusy(false);
      await refreshAll(false, true);
    }
  }

  async function claimOfferedSeat(seatId) {
    if (isRequestInFlight) return;
    setBusy(true, "hold");
    renderSeats();
    try {
      const resp = await fetch("/api/hold/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({ seat_ids: [seatId] }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showMessage(data.error || "Could not claim offered seat.", "error");
      } else {
        hadActiveHold = true;
        showMessage(
          "Claimed " + data.seat_codes.join(", ") + " from the waitlist. Complete payment within 5 minutes.",
          "success"
        );
      }
    } catch (_err) {
      showMessage("Network error while claiming seat.", "error");
    } finally {
      setBusy(false);
      await refreshAll(false, true);
    }
  }

  async function joinWaitlistForCandidate() {
    if (isRequestInFlight || !waitlistCandidate) return;
    const target = waitlistCandidate;
    setBusy(true);
    try {
      const resp = await fetch("/api/waitlist/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({ seat_id: target.id }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showMessage(data.error || "Could not join waitlist.", "error");
      } else {
        waitlistCandidate = null;
        showMessage(
          "Joined waitlist for " + data.seat_code + " (position #" + data.position + ").",
          "success"
        );
      }
    } catch (_err) {
      showMessage("Network error while joining waitlist.", "error");
    } finally {
      setBusy(false);
      await refreshAll(false, true);
    }
  }

  async function leaveWaitlistForSeat(seatId) {
    if (isRequestInFlight) return;
    setBusy(true);
    try {
      const resp = await fetch("/api/waitlist/leave/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({ seat_id: seatId }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showMessage(data.error || "Could not leave waitlist.", "error");
      } else {
        showMessage("Removed from waitlist.", "info");
      }
    } catch (_err) {
      showMessage("Network error while leaving waitlist.", "error");
    } finally {
      setBusy(false);
      await refreshAll(false, true);
    }
  }

  async function payHeldSeats() {
    if (isRequestInFlight) return;
    const myHeldSeats = seats.filter((s) => s.held_by_me);
    if (myHeldSeats.length === 0) return;

    setBusy(true, "pay");
    renderSeats();
    const seatIds = myHeldSeats.map((s) => s.id);
    if (!activeHoldIdempotencyKey) {
      activeHoldIdempotencyKey = generateIdempotencyKey();
    }
    const idempotencyKey = activeHoldIdempotencyKey;

    try {
      const resp = await fetch("/api/pay/", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken"),
        },
        body: JSON.stringify({
          seat_ids: seatIds,
          idempotency_key: idempotencyKey,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        const errorText = data.error || "Payment could not be completed.";
        showMessage(errorText, "error");
        const isFinalFailure =
          resp.status === 402 ||
          (resp.status === 409 &&
            (errorText.toLowerCase().includes("failed") ||
              errorText.toLowerCase().includes("refunded")));
        if (isFinalFailure) {
          activeHoldIdempotencyKey = generateIdempotencyKey();
        }
      } else {
        activeHoldKey = null;
        activeHoldIdempotencyKey = null;
        hadActiveHold = false;
        showMessage(
          "Booking confirmed for " +
            data.seat_codes.join(", ") +
            " (Order #" +
            data.order_id +
            ").",
          "success"
        );
      }
    } catch (_err) {
      showMessage(
        "Network error while processing payment. Click Pay again to retry safely with the same key.",
        "error"
      );
    } finally {
      setBusy(false);
      await refreshAll(false, true);
    }
  }

  for (const pill of statPills) {
    pill.addEventListener("click", () => {
      const target = pill.dataset.statusFilter;
      statusFilter = statusFilter === target && target !== "all" ? "all" : target;
      renderSeats();
    });
  }

  priceFilterEl.addEventListener("change", () => {
    priceFilter = priceFilterEl.value;
    renderSeats();
  });

  clearFiltersBtn.addEventListener("click", () => {
    statusFilter = "all";
    rowFilter = "all";
    priceFilter = "all";
    priceFilterEl.value = "all";
    renderSeats();
  });

  clearSelectionBtn.addEventListener("click", clearSelection);
  holdBtn.addEventListener("click", holdSelected);
  payBtn.addEventListener("click", payHeldSeats);
  refreshBtn.addEventListener("click", () => refreshAll(false, false));
  selectSuggestedBtn.addEventListener("click", selectSuggested);
  joinWaitlistBtn.addEventListener("click", joinWaitlistForCandidate);
  dismissWaitlistBtn.addEventListener("click", () => {
    waitlistCandidate = null;
    renderWaitlistPrompt();
  });

  refreshAll(false, false);
  startCountdown();
  startPolling();
})();
