"use strict";
const $ = (id) => document.getElementById(id);
const paths = {
  bowl: '<path d="M2 12h20c-1 6-4 9-10 9s-9-3-10-9ZM8 22h8M6 9c-2-3 3-3 1-7m5 7c-2-3 3-4 1-8m5 8c-2-3 3-3 1-7"/>',
  spark:
    '<path d="m13 3 2.2 6.8L22 12l-6.8 2.2L13 21l-2.2-6.8L4 12l6.8-2.2L13 3ZM4 2v5M1.5 4.5h5"/>',
  store:
    '<path d="M4 10v10h16V10M3 6l2-3h14l2 3 1 5c-1 3-4 3-5 0-1 3-4 3-5 0-1 3-4 3-5 0-1 3-4 3-5 0l1-5ZM9 20v-6h6v6"/>',
  receipt:
    '<path d="m5 3 2 1 2-1 3 1 3-1 2 1 2-1v18l-3-1-4 1-4-1-3 1V3Zm3 5h8M8 12h8M8 16h5"/>',
  pin: '<path d="M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.7"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  user: '<circle cx="12" cy="8" r="3.8"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',
  volume: '<path d="m3 10 4 0 5-5v14l-5-5H3zM16 8q5 4 0 8m3-11q7 7 0 14"/>',
  flame:
    '<path d="M13 2c1 6-5 6-3 10 1-1 2-2 3-4 5 3 7 7 5 11-2 4-10 4-13-1-2-5 2-9 5-11-1 3 0 4 1 4 1-4 3-6 2-9Z"/>',
  leaf: '<path d="M20 3C8 2 2 7 4 14s16 8 16-11ZM3 21l12-12"/>',
  cake: '<path d="M3 20h18L19 8 4 12v8Zm1-6c3 4 5-2 8 0s5 2 8-1M4 12l11-7 4 3"/><circle cx="15" cy="3" r="1.5"/>',
  mic: '<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 11v1a7 7 0 0 0 14 0v-1m-7 8v3m-4 0h8"/>',
  arrow: '<path d="M12 20V4m-7 7 7-7 7 7"/>',
  shield:
    '<path d="m12 2 8 3v6c0 5-4 8-8 11-4-3-8-6-8-11V5l8-3Zm-4 9 3 3 5-6"/>',
  bag: '<path d="M4 8h16l1 13H3L4 8Zm4 2V7a4 4 0 0 1 8 0v3"/>',
  edit: '<path d="m4 16-1 5 5-1L20 8l-4-4L4 16Zm10-10 4 4"/>',
  close: '<path d="m5 5 14 14M19 5 5 19"/>',
};
const icon = (name) =>
  '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">' +
  paths[name] +
  "</svg>";
document
  .querySelectorAll("[data-icon]")
  .forEach((e) => (e.innerHTML = icon(e.dataset.icon)));
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const fmt = (n) => "₹" + Number(n).toLocaleString("en-IN");
const pretty = (s) => s.replace(/_/g, " ").toLowerCase();
let token = localStorage.getItem("twiggy.token"),
  profile,
  email,
  cart,
  cities = [],
  busy = false,
  speaking = false;
const subscriptions = new Map();
// A fresh page (including a duplicated tab) starts with no authority to confirm another view.
const viewId = crypto.randomUUID();
let visibleConsent = null;
const dietNames = {
  veg: "Vegetarian",
  jain: "Jain",
  eggetarian: "Eggetarian",
  nonveg: "Non-vegetarian",
};
let noticeTimer;
function notice(msg) {
  $("notice").textContent = msg;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($("notice").textContent = ""), 4700);
}
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: {
      Authorization: "Bearer " + (token || ""),
      "Content-Type": "application/json",
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await r.json();
  if (!r.ok) throw Error(value.error || "Request failed.");
  return value;
}
function saveToken(value) {
  token = value;
  localStorage.setItem("twiggy.token", value);
}
function bindButtons(root, selector, fn) {
  root
    .querySelectorAll(selector)
    .forEach(
      (b) =>
        (b.onclick = () =>
          Promise.resolve(fn(b)).catch((e) => notice(e.message))),
    );
}
function renderCart() {
  const count = cart.items.reduce((sum, i) => sum + i.quantity, 0);
  $("count").textContent = count + " item" + (count === 1 ? "" : "s");
  if (!count) {
    $("cart").innerHTML =
      '<div class="empty"><span class="empty-icon">' +
      icon("bag") +
      "</span><strong>Your cart is empty</strong>Your next meal starts with a chat.</div>";
    return;
  }
  $("cart").innerHTML =
    '<div class="cartbody"><small class="note">' +
    esc(cart.items[0].restaurant_name) +
    "</small>" +
    cart.items
      .map(
        (i) =>
          '<div class="row"><div><strong>' +
          esc(i.name) +
          "</strong><small>" +
          fmt(i.price) +
          ' each</small></div><div class="qty"><button aria-label="Remove one portion" data-id="' +
          i.id +
          '" data-delta="-1">−</button>' +
          i.quantity +
          '<button aria-label="Add one portion" data-id="' +
          i.id +
          '" data-delta="1">+</button></div></div>',
      )
      .join("") +
    '<div class="total"><span>Total</span><span>' +
    fmt(cart.total) +
    '</span></div><small class="note">' +
    cart.eta_minutes +
    " min · " +
    esc(cart.address || cart.city) +
    '</small><br><button class="primary" id="review">Review order</button></div>';
  bindButtons($("cart"), "[data-id]", async (b) => {
    if (busy) return;
    const item = cart.items.find((i) => i.id === b.dataset.id);
    cart = await api("/api/cart", "POST", {
      dish_id: item.id,
      quantity: item.quantity + Number(b.dataset.delta),
      mode: "set",
    });
    renderCart();
  });
  $("review").onclick = () => send("Review cart");
}
async function refresh() {
  cart = await api("/api/cart");
  renderCart();
}
function renderProfile() {
  $("city").textContent = profile.city;
  $("tags").innerHTML = [
    dietNames[profile.diet],
    fmt(profile.budget) + " budget",
    ...profile.allergens.map((a) => "No " + pretty(a)),
  ]
    .map((s) => '<span class="tag">' + esc(s) + "</span>")
    .join("");
}
function page(name) {
  ["chat", "kitchens", "orders"].forEach((id) => ($(id).hidden = id !== name));
  document.querySelectorAll("[data-page]").forEach((b) => {
    b.classList.toggle("selected", b.dataset.page === name);
    b.setAttribute("aria-current", b.dataset.page === name ? "page" : "false");
  });
  if (name === "kitchens") kitchens().catch((e) => notice(e.message));
  if (name === "orders") orders().catch((e) => notice(e.message));
}
function addNode(tag, cls, text) {
  const n = document.createElement(tag);
  n.className = cls;
  if (text) n.textContent = text;
  $("messages").append(n);
  $("messages").scrollTop = $("messages").scrollHeight;
  return n;
}
async function readEvents(r, onEvent) {
  if (!r.ok) {
    const e = await r.json();
    throw Error(e.error || "Connection failed.");
  }
  const reader = r.body.getReader(),
    decoder = new TextDecoder();
  let pending = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      pending += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = pending.indexOf("\n\n")) !== -1) {
        const packet = pending.slice(0, sep);
        pending = pending.slice(sep + 2);
        const [kind, payload] = packet.split("\n");
        if (kind.startsWith("event: ") && payload?.startsWith("data: "))
          onEvent(kind.slice(7), JSON.parse(payload.slice(6)));
      }
    }
  } finally {
    reader.releaseLock();
  }
}
async function watchOrder(order) {
  if (subscriptions.has(order.order_id)) return;
  const controller = new AbortController();
  subscriptions.set(order.order_id, controller);
  const node = addNode("div", "milestone", "");
  try {
    await readEvents(
      await fetch("/api/orders/" + order.order_id + "/events", {
        headers: { Authorization: "Bearer " + token },
        signal: controller.signal,
      }),
      (event, o) => {
        if (event === "order")
          node.textContent = o.order_id + " · " + pretty(o.status);
        if (!$("orders").hidden) orders().catch((e) => notice(e.message));
      },
    );
  } catch (err) {
    if (err.name !== "AbortError")
      node.textContent = "Tracking paused. Open Orders for the current status.";
  } finally {
    subscriptions.delete(order.order_id);
  }
}
async function send(text, consent = visibleConsent) {
  if (!text.trim() || busy) return;
  visibleConsent = null;
  busy = true;
  page("chat");
  $("welcome").hidden = true;
  $("message").value = "";
  $("send").disabled = true;
  document
    .querySelectorAll(".consent,.choices button")
    .forEach((b) => (b.disabled = true));
  addNode("div", "bubble me", text);
  let reply,
    trace,
    actions,
    answer = "",
    nextConsent = null,
    turnCompleted = false;
  try {
    await readEvents(
      await fetch("/api/chat", {
        method: "POST",
        headers: {
          Authorization: "Bearer " + token,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ message: text, view_id: viewId, confirmation_id: consent?.confirmation_id }),
      }),
      (kind, payload) => {
        if (kind === "tool") {
          if (!trace) {
            trace = addNode("details", "trace", "");
            trace.innerHTML = "<summary>Tool activity</summary><pre></pre>";
          }
          trace.querySelector("pre").textContent +=
            payload.name + " " + JSON.stringify(payload.arguments) + "\n";
          trace.querySelector("summary").textContent =
            "Tool activity · " + payload.name;
        }
        if (kind === "tool_result" && trace) {
          trace.querySelector("pre").textContent += "  → " + payload + "\n";
        }
        if (kind === "choices") {
          actions = addNode("div", "choices", "");
          payload.forEach((dish, i) => {
            const b = document.createElement("button");
            b.className = "choice";
            b.textContent =
              dish.name +
              " · " +
              fmt(dish.price) +
              " · " +
              dish.eta_minutes +
              " min · " +
              dish.restaurant_name;
            b.onclick = () => {
              if (!busy) send("Pick " + (i + 1));
            };
            actions.append(b);
          });
          document.querySelectorAll(".choices").forEach((group) => {
            if (group !== actions)
              group
                .querySelectorAll("button")
                .forEach((b) => (b.disabled = true));
          });
        }
        if (kind === "preview") {
          cart = payload;
          renderCart();
          for (const dish of cart.items) {
            const listed =
              dish.allergens.map(pretty).join(", ") || "none listed";
            addNode(
              "div",
              "milestone",
              dish.name +
                " · " +
                (dish.jain_friendly ? "Jain-friendly" : dish.veg_type) +
                " · Spice " +
                dish.spice_level +
                "/5 · Allergens: " +
                listed,
            );
          }
        }
        if (kind === "consent") nextConsent = payload;
        if (kind === "delta") {
          if (!reply) reply = addNode("div", "bubble", "");
          answer += payload;
          reply.textContent = answer;
          $("messages").scrollTop = $("messages").scrollHeight;
        }
        if (kind === "order") watchOrder(payload);
        if (kind === "error") {
          nextConsent = null;
          addNode("div", "bubble", payload);
        }
        if (kind === "done") turnCompleted = true;
      },
    );
    if (turnCompleted && nextConsent) {
      visibleConsent = nextConsent;
      const b = addNode("button", "mini consent", "Confirm " + fmt(nextConsent.total));
      b.onclick = () => {
        if (!busy) {
          b.disabled = true;
          send("Yes", nextConsent);
        }
      };
    }
    if (speaking && answer) {
      speechSynthesis.cancel();
      speechSynthesis.speak(new SpeechSynthesisUtterance(answer));
    }
  } catch (e) {
    addNode("div", "bubble", e.message);
  } finally {
    busy = false;
    $("send").disabled = false;
    await refresh().catch((e) => notice(e.message));
    $("message").focus();
  }
}
function modal(title, html) {
  $("mtitle").textContent = title;
  $("mbody").innerHTML = html;
  if (!$("modal").open) $("modal").showModal();
}
function prefs() {
  modal(
    "Food preferences",
    '<form id="profileform"><div class="dual"><label>Delivery city<select name="city">' +
      cities
        .map(
          (c) =>
            "<option " +
            (c === profile.city ? "selected" : "") +
            ">" +
            c +
            "</option>",
        )
        .join("") +
      '</select></label><label>Diet<select name="diet">' +
      Object.entries(dietNames)
        .map(
          ([v, n]) =>
            '<option value="' +
            v +
            '" ' +
            (v === profile.diet ? "selected" : "") +
            ">" +
            n +
            "</option>",
        )
        .join("") +
      '</select></label></div><label>Delivery address<input maxlength="240" name="address" placeholder="Street, building and area" value="' +
      esc(profile.address) +
      '"></label><details><summary>Delivery coordinates for ETA</summary><small class="note">Leave empty to estimate from the city centre.</small><div class="dual"><label>Latitude<input name="lat" type="number" step="any" min="-90" max="90" value="' +
      esc(profile.lat) +
      '"></label><label>Longitude<input name="lng" type="number" step="any" min="-180" max="180" value="' +
      esc(profile.lng) +
      '"></label></div></details><label>Order budget (₹)<input type="number" name="budget" min="1" max="100000" required value="' +
      profile.budget +
      '"></label><fieldset><legend>Exclude allergens</legend><div class="checks">' +
      ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
        .map(
          (a) =>
            '<label><input type="checkbox" name="allergen" value="' +
            a +
            '" ' +
            (profile.allergens.includes(a) ? "checked" : "") +
            "> " +
            pretty(a) +
            "</label>",
        )
        .join("") +
      '</div></fieldset><p class="error" role="alert"></p><button class="primary">Save preferences</button></form><hr><p class="note">' +
      (email ? esc(email) : "You’re using a private guest session.") +
      '</p><button id="authBtn" class="textbtn">' +
      (email ? "Sign out" : "Sign in or create an account") +
      "</button>",
  );
  $("profileform").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      const v = await api("/api/profile", "PUT", {
        city: f.get("city"),
        diet: f.get("diet"),
        address: f.get("address"),
        budget: Number(f.get("budget")),
        allergens: f.getAll("allergen"),
        lat: f.get("lat") ? Number(f.get("lat")) : null,
        lng: f.get("lng") ? Number(f.get("lng")) : null,
      });
      profile = v.profile;
      renderProfile();
      await refresh();
      $("modal").close();
      if (!$("kitchens").hidden) await kitchens();
      notice("Preferences saved.");
    } catch (err) {
      e.target.querySelector(".error").textContent = err.message;
    }
  };
  $("authBtn").onclick = async () => {
    if (email) {
      await api("/api/auth/logout", "POST", {});
      localStorage.removeItem("twiggy.token");
      location.reload();
    } else authForm(false);
  };
}
function authForm(signup) {
  modal(
    signup ? "Create an account" : "Welcome back",
    '<form id="authForm"><label>Email<input type="email" name="email" required autocomplete="username"></label><label>Password<input type="password" name="password" required minlength="8" maxlength="128" autocomplete="' +
      (signup ? "new-password" : "current-password") +
      '"></label><p class="error"></p><button class="primary">' +
      (signup ? "Create account" : "Sign in") +
      '</button></form><hr><button id="switchAuth" class="textbtn">' +
      (signup ? "Already registered? Sign in" : "New here? Create an account") +
      "</button>",
  );
  $("switchAuth").onclick = () => authForm(!signup);
  $("authForm").onsubmit = async (e) => {
    e.preventDefault();
    try {
      const f = new FormData(e.target);
      const { token: t } = await api(
        "/api/auth/" + (signup ? "signup" : "login"),
        "POST",
        { ...Object.fromEntries(f), profile },
      );
      saveToken(t);
      location.reload();
    } catch (err) {
      e.target.querySelector(".error").textContent = err.message;
    }
  };
}
async function kitchens() {
  const r = await api(
    "/api/restaurants?limit=25&query=" + encodeURIComponent($("kquery").value),
  );
  $("klist").innerHTML =
    r.restaurants
      .map(
        (k) =>
          '<div class="row"><div><strong>' +
          esc(k.name) +
          "</strong><small>" +
          esc(k.cuisine) +
          " · ★ " +
          k.rating +
          " · " +
          k.city +
          '</small></div><button class="mini" data-menu="' +
          k.id +
          '">Menu</button></div>',
      )
      .join("") ||
    '<p class="note">No matching kitchens for these preferences.</p>';
  bindButtons($("klist"), "[data-menu]", async (b) => {
    const r = await api("/api/restaurants/" + b.dataset.menu + "/menu");
    modal(
      r.name,
      r.dishes
        .map(
          (d) =>
            '<div class="row"><div><strong>' +
            esc(d.name) +
            "</strong><small>" +
            fmt(d.price) +
            " · " +
            d.eta_minutes +
            " min · Spice " +
            d.spice_level +
            "/5</small><small>Listed allergens: " +
            (d.allergens.map(pretty).join(", ") || "none") +
            '</small></div><button class="mini" data-add="' +
            d.id +
            '">Add</button></div>',
        )
        .join("") || "<p>No eligible dishes.</p>",
    );
    bindButtons($("mbody"), "[data-add]", async (b) => {
      try {
        cart = await api("/api/cart", "POST", { dish_id: b.dataset.add });
        renderCart();
        b.textContent = "Added";
      } catch (e) {
        modal("Cart update", "<p>" + esc(e.message) + "</p>");
      }
    });
  });
}
async function orders() {
  const r = await api("/api/orders");
  $("olist").innerHTML =
    r.orders
      .map(
        (o) =>
          '<div class="row"><div><strong>' +
          esc(o.receipt.items[0].restaurant_name) +
          "</strong><small>" +
          o.order_id +
          " · " +
          pretty(o.status) +
          "</small><small>" +
          o.receipt.items
            .map((i) => i.quantity + " × " + esc(i.name))
            .join(", ") +
          " · " +
          fmt(o.receipt.total) +
          "</small></div>" +
          (["PLACED", "ACCEPTED"].includes(o.status)
            ? '<button class="mini" data-cancel="' +
              o.order_id +
              '">Cancel</button>'
            : "") +
          "</div>",
      )
      .join("") ||
    '<div class="empty"><strong>No orders yet</strong>Your confirmed orders will appear here.</div>';
  bindButtons($("olist"), "[data-cancel]", async (b) => {
    const oid = b.dataset.cancel;
    modal(
      "Cancel this order?",
      "<p>" +
        esc(oid) +
        '</p><button class="primary" id="cancelYes">Cancel order</button>',
    );
    $("cancelYes").onclick = async () => {
      try {
        await api("/api/orders/" + oid + "/cancel", "POST", {});
        $("modal").close();
        await orders();
      } catch (e) {
        notice(e.message);
      }
    };
  });
}
async function start() {
  cities = (await api("/api/config")).cities;
  if (token) {
    const r = await fetch("/api/profile", {
      headers: { Authorization: "Bearer " + token },
    });
    if (r.status === 401) token = null;
    else if (!r.ok) throw Error("Could not load your profile.");
  }
  if (!token)
    saveToken(
      (
        await api("/api/eval/token", "POST", {
          city: "Bengaluru",
          diet: "veg",
          budget: 500,
        })
      ).token,
    );
  ({ profile, email } = await api("/api/profile"));
  renderProfile();
  await refresh();
  const hour = new Date().getHours();
  $("greeting").textContent =
    hour < 12 ? "GOOD MORNING" : hour < 17 ? "GOOD AFTERNOON" : "GOOD EVENING";
  bindButtons(document, "[data-page]", (b) => page(b.dataset.page));
  bindButtons(document, "[data-prompt]", (b) => send(b.dataset.prompt));
  $("location").onclick = $("account").onclick = $("editprefs").onclick = prefs;
  $("connect").onclick = () => {
    modal(
      "Connect an assistant",
      '<p>Choose Streamable HTTP in your MCP client. Use this endpoint and your own bearer token to access the same cart.</p><label>Endpoint<input id="endpoint" readonly></label><button id="copyToken" class="primary">Copy bearer token</button><p class="note">Anyone with this token can access your Twiggy account. Share it only with your chosen assistant.</p>',
    );
    $("endpoint").value = location.origin + "/mcp";
    $("copyToken").onclick = async () => {
      try {
        await navigator.clipboard.writeText(token);
        $("copyToken").textContent = "Copied";
      } catch {
        notice(
          "Clipboard unavailable. Create a token with POST /api/eval/token.",
        );
      }
    };
  };
  $("close").onclick = () => $("modal").close();
  $("composer").onsubmit = (e) => {
    e.preventDefault();
    send($("message").value);
  };
  $("ksearch").onsubmit = (e) => {
    e.preventDefault();
    kitchens().catch((err) => notice(err.message));
  };
  $("sound").onclick = () => {
    if (!window.speechSynthesis)
      return notice("Spoken replies are unavailable in this browser.");
    speaking = !speaking;
    $("sound").classList.toggle("active", speaking);
    $("sound").setAttribute("aria-pressed", String(speaking));
    if (!speaking) speechSynthesis.cancel();
  };
  const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  $("mic").onclick = () => {
    if (!Speech) return notice("Voice input is unavailable in this browser.");
    const rec = new Speech();
    rec.lang = "en-IN";
    rec.onstart = () => $("mic").classList.add("active");
    rec.onend = () => $("mic").classList.remove("active");
    rec.onresult = (e) => {
      $("message").value = e.results[0][0].transcript;
      $("message").focus();
    };
    rec.onerror = (e) => notice("Voice input: " + e.error);
    rec.start();
  };
  const recent = (await api("/api/orders")).orders.find(
    (o) => !["DELIVERED", "CANCELLED"].includes(o.status),
  );
  if (recent) watchOrder(recent);
}
start().catch((e) => {
  notice(e.message);
  $("welcome").innerHTML =
    '<p class="error">Unable to connect. Reload to try again.</p>';
});
