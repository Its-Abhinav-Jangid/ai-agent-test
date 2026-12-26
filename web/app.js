(function ($) {
  "use strict";

  $(function () {
    var $prompt = $("#prompt");
    var $sendBtn = $("#send-btn");
    var $messages = $("#messages");
    var $chatScroll = $("#chat-scroll");
    var $emptyState = $("#empty-state");
    var $activityList = $("#activity-list");
    var $activityScroll = $("#activity-scroll");
    var $activityEmpty = $("#activity-empty");
    var $statusPill = $("#status-pill");
    var $statusText = $("#status-text");
    var $modelName = $("#model-name");
    var $themeToggle = $("#theme-toggle");
    var $apiKeyBtn = $("#api-key-btn");
    var $apiKeyModal = $("#api-key-modal");
    var $apiKeyForm = $("#api-key-form");
    var $apiKeyInput = $("#api-key-input");
    var $apiKeyStatus = $("#api-key-status");
    var $apiKeyRemember = $("#api-key-remember");
    var $apiKeyError = $("#api-key-error");
    var $apiKeyClear = $("#api-key-clear");
    var $apiKeyVisibility = $("#api-key-visibility");

    var API_KEY_STORAGE_KEY = "scheme_saathi_gemini_api_key";
    var serverKeySet = null;
    var customApiKeyState = loadStoredApiKey();
    var customApiKey = customApiKeyState.key;
    var rememberApiKey = customApiKeyState.remember;

    var sessionId = getSessionId();
    var eventSource = null;
    var busy = false;
    var runFinished = true;
    var taskElements = {};
    var lastToolEntry = null;

    // ----------------------------------------------------------------
    // Theme (light / dark)
    // ----------------------------------------------------------------

    function currentTheme() {
      return document.documentElement.getAttribute("data-theme") === "dark"
        ? "dark"
        : "light";
    }

    function updateThemeToggle() {
      var isDark = currentTheme() === "dark";
      var label = isDark ? "Switch to light mode" : "Switch to dark mode";
      $themeToggle
        .attr("title", label)
        .attr("aria-label", label)
        .attr("aria-pressed", isDark ? "true" : "false");
    }

    function setTheme(theme) {
      if (theme === "dark") {
        document.documentElement.setAttribute("data-theme", "dark");
      } else {
        document.documentElement.removeAttribute("data-theme");
      }
      try {
        localStorage.setItem("agent_theme", theme);
      } catch (err) {
        // localStorage may be unavailable
      }
      updateThemeToggle();
    }

    $themeToggle.on("click", function () {
      setTheme(currentTheme() === "dark" ? "light" : "dark");
    });

    // ----------------------------------------------------------------
    // Custom Gemini API key (browser-side only)
    // ----------------------------------------------------------------

    function loadStoredApiKey() {
      try {
        var sessionVal = window.sessionStorage.getItem(API_KEY_STORAGE_KEY);
        if (sessionVal) return { key: sessionVal, remember: false };
      } catch (err) {
        // sessionStorage may be unavailable
      }
      try {
        var localVal = window.localStorage.getItem(API_KEY_STORAGE_KEY);
        if (localVal) return { key: localVal, remember: true };
      } catch (err) {
        // localStorage may be unavailable
      }
      return { key: "", remember: false };
    }

    function persistApiKey(key, remember) {
      customApiKey = key;
      rememberApiKey = Boolean(remember);
      try {
        window.sessionStorage.removeItem(API_KEY_STORAGE_KEY);
      } catch (err) {}
      try {
        window.localStorage.removeItem(API_KEY_STORAGE_KEY);
      } catch (err) {}

      if (key) {
        try {
          var target = remember ? window.localStorage : window.sessionStorage;
          target.setItem(API_KEY_STORAGE_KEY, key);
        } catch (err) {
          // Storage may be unavailable; keep in memory for this page view.
        }
      }
      updateApiKeyUI();
    }

    function maskApiKey(key) {
      if (!key) return "";
      if (key.length <= 8) return "••••";
      return key.slice(0, 4) + "••••" + key.slice(-4);
    }

    function updateApiKeyUI() {
      var hasCustom = Boolean(customApiKey);
      var needsKey = !hasCustom && serverKeySet === false;
      var state = hasCustom ? "custom" : needsKey ? "missing" : "default";
      var label = hasCustom
        ? "Custom Gemini API key active (" + maskApiKey(customApiKey) + ")"
        : needsKey
          ? "Gemini API key required"
          : "Configure Gemini API key";

      $apiKeyBtn
        .attr("data-state", state)
        .attr("title", label)
        .attr("aria-label", label);

      if (hasCustom) {
        $apiKeyStatus.text(
          "Using your custom key (" + maskApiKey(customApiKey) + ") for requests in this browser."
        );
        $apiKeyClear
          .prop("hidden", false)
          .text(serverKeySet === false ? "Remove key" : "Use server key");
      } else if (serverKeySet === false) {
        $apiKeyStatus.text(
          "No server key is configured. Enter your Gemini API key to send requests."
        );
        $apiKeyClear.prop("hidden", true);
      } else {
        $apiKeyStatus.text(
          "Using the server's default key. Enter your own key to override it."
        );
        $apiKeyClear.prop("hidden", true);
      }

      if (!busy && runFinished) {
        if (needsKey) {
          setStatus("API key needed", "error");
        } else if ($statusText.text() === "API key needed" || $statusText.text() === "GEMINI_API_KEY missing") {
          setStatus("Ready", "idle");
        }
      }
    }

    function setKeyVisibility(visible) {
      $apiKeyInput.attr("type", visible ? "text" : "password");
      $apiKeyVisibility
        .attr("aria-pressed", visible ? "true" : "false")
        .attr("aria-label", visible ? "Hide key" : "Show key")
        .attr("title", visible ? "Hide key" : "Show key");
    }

    function openApiKeyModal() {
      updateApiKeyUI();
      $apiKeyInput.val(customApiKey);
      $apiKeyRemember.prop("checked", rememberApiKey);
      $apiKeyError.prop("hidden", true).text("");
      setKeyVisibility(false);
      $apiKeyModal.prop("hidden", false);
      $apiKeyBtn.attr("aria-expanded", "true");
      window.setTimeout(function () {
        $apiKeyInput.trigger("focus");
      }, 0);
    }

    function closeApiKeyModal() {
      if ($apiKeyModal.prop("hidden")) return;
      $apiKeyModal.prop("hidden", true);
      $apiKeyBtn.attr("aria-expanded", "false");
      setKeyVisibility(false);
      $apiKeyBtn.trigger("focus");
    }

    $apiKeyBtn.on("click", openApiKeyModal);
    $("#api-key-close, #api-key-cancel").on("click", closeApiKeyModal);

    $apiKeyModal.on("click", function (event) {
      if (event.target === this) {
        closeApiKeyModal();
      }
    });

    $(document).on("keydown", function (event) {
      if (event.key === "Escape" && !$apiKeyModal.prop("hidden")) {
        closeApiKeyModal();
      }
    });

    $apiKeyVisibility.on("click", function () {
      var isVisible = $apiKeyInput.attr("type") === "text";
      setKeyVisibility(!isVisible);
    });

    $apiKeyForm.on("submit", function (event) {
      event.preventDefault();
      var value = ($apiKeyInput.val() || "").trim();
      if (!value) {
        $apiKeyError.text("Enter an API key, or click Cancel.").prop("hidden", false);
        $apiKeyInput.trigger("focus");
        return;
      }
      if (value.length > 512 || /\s/.test(value)) {
        $apiKeyError.text("API keys cannot contain spaces or exceed 512 characters.").prop("hidden", false);
        $apiKeyInput.trigger("focus");
        return;
      }
      persistApiKey(value, $apiKeyRemember.prop("checked"));
      closeApiKeyModal();
    });

    $apiKeyClear.on("click", function () {
      persistApiKey("", false);
      $apiKeyInput.val("");
      $apiKeyError.prop("hidden", true).text("");
      closeApiKeyModal();
    });

    // ----------------------------------------------------------------
    // Session id
    // ----------------------------------------------------------------

    function makeId() {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID();
      }
      return "s-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
    }

    function saveSessionId(id) {
      try {
        localStorage.setItem("agent_session_id", id);
      } catch (err) {
        // localStorage may be unavailable (private mode, etc.)
      }
    }

    function getSessionId() {
      var id = null;
      try {
        id = localStorage.getItem("agent_session_id");
      } catch (err) {
        id = null;
      }
      if (!id) {
        id = makeId();
        saveSessionId(id);
      }
      return id;
    }

    // ----------------------------------------------------------------
    // Markdown rendering (safe: everything is escaped first)
    // ----------------------------------------------------------------

    function escapeHtml(value) {
      return String(value == null ? "" : value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function inlineMd(text) {
      var s = escapeHtml(text);
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(
        /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
      );
      return s;
    }

    function renderMarkdown(source) {
      var lines = String(source || "").replace(/\r\n/g, "\n").split("\n");
      var html = [];
      var listType = null;
      var inCode = false;
      var codeLines = [];

      function closeList() {
        if (listType) {
          html.push("</" + listType + ">");
          listType = null;
        }
      }

      function openList(type) {
        if (listType !== type) {
          closeList();
          html.push("<" + type + ">");
          listType = type;
        }
      }

      lines.forEach(function (line) {
        if (/^```/.test(line.trim())) {
          closeList();
          if (inCode) {
            html.push("<pre><code>" + escapeHtml(codeLines.join("\n")) + "</code></pre>");
            codeLines = [];
            inCode = false;
          } else {
            inCode = true;
          }
          return;
        }

        if (inCode) {
          codeLines.push(line);
          return;
        }

        if (!line.trim()) {
          closeList();
          return;
        }

        var heading = line.match(/^(#{1,4})\s+(.*)$/);
        if (heading) {
          closeList();
          var level = Math.min(heading[1].length, 4);
          html.push("<h" + level + ">" + inlineMd(heading[2]) + "</h" + level + ">");
          return;
        }

        var bullet = line.match(/^\s*[-*+]\s+(.*)$/);
        if (bullet) {
          openList("ul");
          html.push("<li>" + inlineMd(bullet[1]) + "</li>");
          return;
        }

        var numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
        if (numbered) {
          openList("ol");
          html.push("<li>" + inlineMd(numbered[1]) + "</li>");
          return;
        }

        closeList();
        html.push("<p>" + inlineMd(line) + "</p>");
      });

      if (inCode) {
        html.push("<pre><code>" + escapeHtml(codeLines.join("\n")) + "</code></pre>");
      }
      closeList();
      return html.join("");
    }

    // ----------------------------------------------------------------
    // Structured answer rendering (DiscoveryAnswer JSON)
    // ----------------------------------------------------------------

    function isStructuredAnswer(value) {
      return (
        value !== null &&
        typeof value === "object" &&
        !$.isArray(value) &&
        (typeof value.summary === "string" || $.isArray(value.schemes))
      );
    }

    function safeUrl(value) {
      var trimmed = String(value == null ? "" : value).trim();
      return /^https?:\/\//i.test(trimmed) ? trimmed : "";
    }

    function inlineText(value) {
      return inlineMd(String(value == null ? "" : value));
    }

    function nonEmptyList(value) {
      return $.isArray(value) && value.length > 0;
    }

    function listHtml(items, options) {
      options = options || {};
      var list = $.isArray(items) ? items : [];
      if (!list.length) {
        return options.emptyText
          ? '<p class="scheme-empty">' + escapeHtml(options.emptyText) + "</p>"
          : "";
      }
      var tag = options.ordered ? "ol" : "ul";
      var cls = options.className ? ' class="' + escapeHtml(options.className) + '"' : "";
      return (
        "<" + tag + cls + ">" +
        list
          .map(function (item) {
            return "<li>" + inlineText(item) + "</li>";
          })
          .join("") +
        "</" + tag + ">"
      );
    }

    function sectionHtml(title, bodyHtml, extraClass) {
      if (!bodyHtml) return "";
      var cls = "scheme-section" + (extraClass ? " " + extraClass : "");
      return (
        '<section class="' + cls + '"><h4>' +
        escapeHtml(title) +
        "</h4>" + bodyHtml + "</section>"
      );
    }

    function renderSourceList(sources) {
      var list = $.isArray(sources) ? sources : [];
      var rows = [];
      list.forEach(function (src) {
        if (!src || typeof src !== "object") return;
        var label = String(src.label || "Source").trim() || "Source";
        var href = safeUrl(src.url);
        var title = href
          ? '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(label) + "</a>"
          : escapeHtml(label);
        var meta = [];
        if (src.endpoint) {
          meta.push("Endpoint: <code>" + escapeHtml(src.endpoint) + "</code>");
        }
        if (src.retrieved_at) {
          meta.push("Retrieved: " + escapeHtml(src.retrieved_at));
        }
        rows.push(
          "<li>" + title +
          (meta.length ? '<div class="source-meta">' + meta.join(" · ") + "</div>" : "") +
          "</li>"
        );
      });
      if (!rows.length) return "";
      return '<ul class="source-list">' + rows.join("") + "</ul>";
    }

    function renderSchemeCard(scheme, index) {
      if (!scheme || typeof scheme !== "object") return "";
      var html = [];
      var name = String(scheme.name || "Scheme").trim() || "Scheme";
      var chips = [];
      if (scheme.short_title && scheme.short_title !== name) chips.push(scheme.short_title);
      if (scheme.level) chips.push(scheme.level);
      if (scheme.scheme_for) chips.push(scheme.scheme_for);
      $.each(scheme.categories || [], function (_, category) {
        if (category) chips.push(category);
      });

      html.push('<article class="scheme-card">');
      html.push('<header class="scheme-head">');
      html.push('<span class="scheme-index" aria-hidden="true">' + (index + 1) + "</span>");
      html.push('<div class="scheme-title">');
      html.push('<h3 class="scheme-name">' + inlineText(name) + "</h3>");
      if (chips.length) {
        html.push(
          '<div class="scheme-chips">' +
            chips
              .map(function (chip) {
                return '<span class="chip">' + escapeHtml(chip) + "</span>";
              })
              .join("") +
            "</div>"
        );
      }
      var idBits = [];
      if (scheme.scheme_id) idBits.push("Scheme ID " + scheme.scheme_id);
      if (scheme.slug) idBits.push("slug " + scheme.slug);
      if (idBits.length) {
        html.push('<div class="scheme-ids">' + escapeHtml(idBits.join(" · ")) + "</div>");
      }
      html.push("</div>");
      var pageUrl = safeUrl(scheme.myscheme_url);
      if (pageUrl) {
        html.push(
          '<a class="scheme-link" href="' + escapeHtml(pageUrl) +
          '" target="_blank" rel="noopener noreferrer">MyScheme page ↗</a>'
        );
      }
      html.push("</header>");

      if (scheme.why_it_may_fit) {
        html.push(
          '<p class="scheme-fit"><strong>Why it may fit:</strong> ' +
          inlineText(scheme.why_it_may_fit) + "</p>"
        );
      }

      html.push('<div class="scheme-grid">');
      html.push(
        sectionHtml(
          "Key benefits",
          listHtml(scheme.benefits, {
            emptyText: "No benefits were found in the retrieved MyScheme details.",
          })
        )
      );
      html.push(
        sectionHtml(
          "Eligibility",
          listHtml(scheme.eligibility, {
            emptyText: "No eligibility details were found in the retrieved MyScheme details.",
          })
        )
      );
      if (nonEmptyList(scheme.missing_information)) {
        html.push(
          sectionHtml(
            "Missing information",
            listHtml(scheme.missing_information),
            "scheme-missing"
          )
        );
      }
      var documentsHtml = listHtml(scheme.required_documents, {
        emptyText: scheme.documents_note
          ? ""
          : "No required documents were listed in the retrieved MyScheme data.",
      });
      if (scheme.documents_note) {
        documentsHtml += '<p class="scheme-note">' + inlineText(scheme.documents_note) + "</p>";
      }
      html.push(sectionHtml("Required documents", documentsHtml));

      var applyHtml = "";
      if (scheme.application_mode) {
        applyHtml += '<p class="scheme-note">Mode: ' + escapeHtml(scheme.application_mode) + "</p>";
      }
      applyHtml += listHtml(scheme.application_steps, {
        ordered: true,
        emptyText: "No application steps were found in the retrieved MyScheme details.",
      });
      html.push(sectionHtml("How to apply", applyHtml));
      html.push("</div>");

      if (nonEmptyList(scheme.faqs) || scheme.faqs_note) {
        var faqHtml = "";
        if (nonEmptyList(scheme.faqs)) {
          faqHtml += scheme.faqs
            .map(function (faq) {
              if (!faq || typeof faq !== "object") return "";
              return (
                '<details class="faq-item"><summary>' +
                inlineText(faq.question || "Question") +
                '</summary><div class="faq-answer">' +
                inlineText(faq.answer || "") +
                "</div></details>"
              );
            })
            .join("");
        }
        if (scheme.faqs_note) {
          faqHtml += '<p class="scheme-note">' + inlineText(scheme.faqs_note) + "</p>";
        }
        html.push(
          '<section class="scheme-section scheme-wide"><h4>FAQs</h4>' +
          faqHtml + "</section>"
        );
      }

      if (nonEmptyList(scheme.news) || scheme.news_note) {
        var newsHtml = "";
        if (nonEmptyList(scheme.news)) {
          newsHtml +=
            '<ul class="news-list">' +
            scheme.news
              .map(function (item) {
                if (!item || typeof item !== "object") return "";
                var title = String(item.title || "Update").trim() || "Update";
                var href = safeUrl(item.url);
                var linked = href
                  ? '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(title) + "</a>"
                  : escapeHtml(title);
                var meta = item.published_at
                  ? '<span class="news-date">' + escapeHtml(item.published_at) + "</span>"
                  : "";
                var summary = item.summary
                  ? '<p class="news-summary">' + inlineText(item.summary) + "</p>"
                  : "";
                return (
                  '<li><div class="news-head">' + linked + meta + "</div>" +
                  summary + "</li>"
                );
              })
              .join("") +
            "</ul>";
        }
        if (scheme.news_note) {
          newsHtml += '<p class="scheme-note">' + inlineText(scheme.news_note) + "</p>";
        }
        html.push(
          '<section class="scheme-section scheme-wide"><h4>News</h4>' +
          newsHtml + "</section>"
        );
      }

      if (nonEmptyList(scheme.source_notes)) {
        html.push(
          '<section class="scheme-section scheme-wide"><h4>Source notes</h4>' +
          listHtml(scheme.source_notes) + "</section>"
        );
      }
      var sourcesHtml = renderSourceList(scheme.sources);
      if (sourcesHtml) {
        html.push(
          '<section class="scheme-section scheme-wide"><h4>Sources</h4>' +
          sourcesHtml + "</section>"
        );
      }

      html.push("</article>");
      return html.join("");
    }

    function formatTokenNumber(value) {
      var num = Number(value);
      if (!isFinite(num) || num < 0) num = 0;
      return Math.round(num).toLocaleString("en-US");
    }

    function renderUsageStats(usage) {
      if (!usage || typeof usage !== "object" || $.isArray(usage)) return "";
      var input = Number(usage.input_tokens || 0);
      var output = Number(usage.output_tokens || 0);
      var total = Number(usage.total_tokens || 0);
      var calls = Number(usage.llm_calls || 0);
      if (!input && !output && !total && !calls) return "";

      function stat(label, value) {
        return (
          '<span class="usage-stat"><span class="usage-label">' +
          escapeHtml(label) +
          "</span> " +
          escapeHtml(formatTokenNumber(value)) +
          "</span>"
        );
      }

      var html = '<div class="answer-usage">';
      html += '<span class="usage-title">Tokens used</span>';
      html += stat("input", input);
      html += stat("output", output);
      html += stat("total", total);
      if (calls) html += stat("model calls", calls);
      html += "</div>";

      var stages = usage.stages;
      if (stages && typeof stages === "object" && !$.isArray(stages)) {
        var bits = [];
        ["planner", "executor", "synthesizer"].forEach(function (name) {
          var stage = stages[name];
          if (!stage || typeof stage !== "object") return;
          var stageTotal = Number(stage.total_tokens || 0);
          var stageCalls = Number(stage.calls || 0);
          if (!stageTotal && !stageCalls) return;
          var label = name.charAt(0).toUpperCase() + name.slice(1);
          bits.push(
            '<span class="usage-stage">' +
              escapeHtml(label) +
              " " +
              escapeHtml(formatTokenNumber(stageTotal)) +
              (stageCalls > 1
                ? " · " + escapeHtml(formatTokenNumber(stageCalls)) + " calls"
                : "") +
              "</span>"
          );
        });
        if (bits.length) {
          html += '<div class="usage-stages">' + bits.join("") + "</div>";
        }
      }
      return html;
    }

    function renderStructuredAnswer(answer) {
      var html = [];
      var summary = typeof answer.summary === "string" ? answer.summary.trim() : "";
      if (summary) {
        html.push('<div class="answer-summary">' + renderMarkdown(summary) + "</div>");
      }

      var schemes = $.isArray(answer.schemes)
        ? answer.schemes.filter(function (scheme) {
            return scheme && typeof scheme === "object";
          })
        : [];
      if (schemes.length) {
        html.push(
          '<div class="scheme-list">' +
            schemes
              .map(function (scheme, index) {
                return renderSchemeCard(scheme, index);
              })
              .join("") +
            "</div>"
        );
      } else if (!summary) {
        html.push('<p class="scheme-empty">No schemes were returned for this request.</p>');
      }

      if (nonEmptyList(answer.next_steps)) {
        html.push(
          '<section class="answer-section"><h3>Next steps</h3>' +
            listHtml(answer.next_steps, { ordered: true }) + "</section>"
        );
      }
      if (nonEmptyList(answer.notes)) {
        html.push(
          '<section class="answer-section answer-notes"><h3>Notes</h3>' +
            listHtml(answer.notes) + "</section>"
        );
      }
      var additionalSources = renderSourceList(answer.additional_sources);
      if (additionalSources) {
        html.push(
          '<section class="answer-section"><h3>Additional sources</h3>' +
            additionalSources + "</section>"
        );
      }
      var usageHtml = renderUsageStats(answer.usage);
      if (usageHtml) {
        html.push(usageHtml);
      }
      var disclaimer = typeof answer.disclaimer === "string" ? answer.disclaimer.trim() : "";
      if (disclaimer) {
        html.push('<p class="answer-disclaimer">' + escapeHtml(disclaimer) + "</p>");
      }
      return html.join("");
    }

    // ----------------------------------------------------------------
    // Status + composer helpers
    // ----------------------------------------------------------------

    function setStatus(text, state) {
      $statusText.text(text);
      $statusPill.attr("data-state", state || "idle");
    }

    function autoResize() {
      var el = $prompt[0];
      if (!el) return;
      el.style.height = "auto";
      el.style.height = Math.min(el.scrollHeight, 180) + "px";
    }

    function updateComposerState() {
      var hasText = $.trim($prompt.val()).length > 0;
      $sendBtn.prop("disabled", busy || !hasText);
    }

    function scrollChatToBottom() {
      $chatScroll.stop(true).animate({ scrollTop: $chatScroll[0].scrollHeight }, 200);
    }

    // ----------------------------------------------------------------
    // Chat messages
    // ----------------------------------------------------------------

    function addMessage(role, contentText) {
      $emptyState.hide();
      var isUser = role === "user";
      var $msg = $('<div class="msg ' + role + '"></div>');
      var $role = $('<div class="msg-role"></div>').text(isUser ? "You" : "Agent");
      var $body = $('<div class="msg-body"></div>');
      var $bubble = $('<div class="msg-bubble"></div>');

      if (isUser) {
        $bubble.text(contentText);
      } else {
        $bubble.html(renderMarkdown(contentText));
      }

      $body.append($bubble);
      $msg.append($role, $body);
      $messages.append($msg);
      scrollChatToBottom();
      return $msg;
    }

    function addAssistantPlaceholder() {
      var $msg = addMessage("assistant", "");
      $msg.find(".msg-bubble").html(
        '<div class="typing-caption">Planning and searching' +
          '<span class="typing"><span></span><span></span><span></span></span>' +
          "</div>"
      );
      return $msg;
    }

    function setAssistantAnswer($msg, answer) {
      var $bubble = $msg.find(".msg-bubble");
      if (isStructuredAnswer(answer)) {
        $bubble
          .addClass("is-structured")
          .html(renderStructuredAnswer(answer));
      } else {
        $bubble
          .removeClass("is-structured")
          .html(renderMarkdown(answer || ""));
      }
      scrollChatToBottom();
    }

    function setAssistantError($msg, text) {
      var html = '<span class="error-text">' + escapeHtml(text) + "</span>";
      if ($msg && $msg.length) {
        $msg.find(".msg-bubble").html(html);
        scrollChatToBottom();
      } else {
        addMessage("assistant", "").find(".msg-bubble").html(html);
      }
    }

    // ----------------------------------------------------------------
    // Activity panel
    // ----------------------------------------------------------------

    function isNearBottom($el) {
      var el = $el[0];
      if (!el) return true;
      return el.scrollHeight - el.scrollTop - el.clientHeight < 90;
    }

    function scrollActivity(wasNearBottom) {
      if (wasNearBottom) {
        $activityScroll.stop(true).animate(
          { scrollTop: $activityScroll[0].scrollHeight },
          180
        );
      }
    }

    function clearActivity() {
      taskElements = {};
      lastToolEntry = null;
      $activityList.empty();
      $activityEmpty.show();
    }

    function addActivity(kind, title, sub, opts) {
      opts = opts || {};
      var near = isNearBottom($activityScroll);
      $activityEmpty.hide();

      var $item = $('<div class="act-item"></div>').addClass("act-" + kind);
      var $icon = $('<div class="act-icon"></div>').text(opts.icon || "•");
      var $body = $('<div class="act-body"></div>');
      $body.append($('<div class="act-title"></div>').text(title));
      if (sub) {
        $body.append($('<div class="act-sub"></div>').text(sub));
      }
      $item.append($icon, $body);
      $activityList.append($item);
      scrollActivity(near);
      return $item;
    }

    function upsertTask(taskId, status, description) {
      var near = isNearBottom($activityScroll);
      $activityEmpty.hide();

      var $item = taskElements[taskId];
      if (!$item) {
        $item = $('<div class="act-item act-task"></div>').attr("data-task-id", taskId);
        $item.append($('<div class="act-icon"></div>'));
        var $body = $('<div class="act-body"></div>');
        $body.append($('<div class="act-title"></div>'));
        $body.append($('<div class="act-sub"></div>'));
        $item.append($body);
        $activityList.append($item);
        taskElements[taskId] = $item;
      }

      $item.removeClass("is-pending is-progress is-done");
      var statusLabel;
      var icon;

      if (status === "in_progress") {
        $item.addClass("is-progress");
        statusLabel = "In progress";
        icon = "◐";
      } else if (status === "done") {
        $item.addClass("is-done");
        statusLabel = "Done";
        icon = "✓";
      } else {
        $item.addClass("is-pending");
        statusLabel = "Pending";
        icon = String(taskId);
      }

      $item.find(".act-icon").text(icon);
      $item.find(".act-title").text(description);
      $item.find(".act-sub").text("Task " + taskId + " · " + statusLabel);
      scrollActivity(near);
    }

    function attachToolDetail($entry, label, content, openByDefault, isError) {
      if (!$entry || !$entry.length) return;
      var near = isNearBottom($activityScroll);
      var $details = $('<details class="act-details"></details>');
      if (openByDefault) {
        $details.attr("open", "open");
      }
      $details.append($('<summary></summary>').text(label + (isError ? " (error)" : "")));
      $details.append($('<pre></pre>').text(content));
      $entry.find(".act-body").append($details);
      if (isError) {
        $entry.addClass("act-error");
      }
      scrollActivity(near);
    }

    function handleLog(evt) {
      var msg = evt.message || "";
      var level = evt.level || "INFO";
      var m;

      if (level === "ERROR") {
        addActivity("error", "Error", msg, { icon: "!" });
        return;
      }

      if (level === "WARNING") {
        addActivity("warn", "Warning", msg, { icon: "!" });
        return;
      }

      if ((m = msg.match(/^Plan \((\d+) tasks?\):?/))) {
        var taskWord = m[1] === "1" ? "task" : "tasks";
        addActivity("plan", "Plan created", m[1] + " " + taskWord, { icon: "≡" });
        setStatus("Plan ready · " + m[1] + " " + taskWord, "busy");
        return;
      }

      if ((m = msg.match(/^\s*\[(pending|in_progress|done)\]\s+(\d+)\.\s+(.+)$/))) {
        upsertTask(Number(m[2]), m[1], m[3]);
        return;
      }

      if ((m = msg.match(/^Task (\d+) \[(in_progress|done)\]:\s*(.+)$/))) {
        upsertTask(Number(m[1]), m[2], m[3]);
        if (m[2] === "in_progress") {
          setStatus("Task " + m[1] + " in progress", "busy");
        } else {
          setStatus("Task " + m[1] + " complete", "busy");
        }
        return;
      }

      if ((m = msg.match(/^Connected to MCP server:\s*(.+)$/))) {
        var server = m[1];
        if (/myscheme/i.test(server)) {
          addActivity("meta", "Connected · MyScheme MCP (primary)", server, { icon: "·" });
        } else if (/exa/i.test(server)) {
          addActivity("meta", "Connected · Exa MCP (supplementary)", server, { icon: "·" });
        } else {
          addActivity("meta", "Connected to MCP server", server, { icon: "·" });
        }
        return;
      }

      if ((m = msg.match(/^Loaded (\d+) MCP tool\(s\) from ([^:]+):\s*(.*)$/))) {
        addActivity("meta", "Tools loaded · " + m[2] + " (" + m[1] + ")", m[3], { icon: "·" });
        return;
      }

      if ((m = msg.match(/^Loaded \d+ MCP tool\(s\):\s*(.*)$/))) {
        addActivity("meta", "Tools loaded", m[1], { icon: "·" });
        return;
      }

      if ((m = msg.match(/^MCP tool call:\s*(.+)$/))) {
        lastToolEntry = addActivity("tool", "Tool call · " + m[1], "", { icon: "→" });
        setStatus("Calling " + m[1], "busy");
        return;
      }

      if ((m = msg.match(/^MCP tool arguments:\s*([\s\S]*)$/))) {
        attachToolDetail(lastToolEntry, "Arguments", m[1], true, false);
        return;
      }

      if ((m = msg.match(/^MCP tool response \[(.*?)\] \(is_error=(true|false|True|False)\):\s*([\s\S]*)$/))) {
        var isError = m[2].toLowerCase() === "true";
        attachToolDetail(lastToolEntry, "Response [" + m[1] + "]", m[3], false, isError);
        if (isError) {
          setStatus("Tool error · " + m[1], "error");
        }
        return;
      }

      if (/^Step \d+: executing tool/.test(msg)) {
        return;
      }

      if (/^(planner|agent step \d+|synthesizer) tokens:/.test(msg)) {
        return;
      }

      if (/planner response|Failed to parse/i.test(msg)) {
        addActivity("warn", "Planner fallback", msg, { icon: "!" });
        return;
      }

      if (msg.trim()) {
        addActivity("meta", "Log", msg, { icon: "·" });
      }
    }

    // ----------------------------------------------------------------
    // Agent run events (SSE)
    // ----------------------------------------------------------------

    function handleEvent(evt, $assistantMsg) {
      if (evt.type === "log") {
        handleLog(evt);
        return;
      }

      if (evt.type === "answer") {
        setAssistantAnswer($assistantMsg, evt.content || "");
        setStatus("Done", "ok");
        return;
      }

      if (evt.type === "error") {
        setAssistantError($assistantMsg, evt.message || "Unknown error");
        setStatus("Error", "error");
        addActivity("error", "Run failed", evt.message || "", { icon: "!" });
        return;
      }
    }

    function closeEventSource() {
      if (eventSource) {
        eventSource.close();
        eventSource = null;
      }
    }

    function finishRun(finalStatus) {
      if (runFinished) return;
      runFinished = true;
      busy = false;
      closeEventSource();
      setStatus(finalStatus || "Ready", finalStatus === "Error" ? "error" : "ok");
      $prompt.prop("disabled", false);
      autoResize();
      updateComposerState();
      $prompt.trigger("focus");

      window.setTimeout(function () {
        if (!busy && runFinished) {
          setStatus("Ready", "idle");
        }
      }, 2600);
    }

    function subscribeToRun(runId, $assistantMsg) {
      if (!window.EventSource) {
        setAssistantError(
          $assistantMsg,
          "This browser does not support live updates (EventSource)."
        );
        finishRun("Error");
        return;
      }

      closeEventSource();
      var errorCount = 0;
      eventSource = new EventSource(
        "/api/runs/" + encodeURIComponent(runId) + "/events"
      );

      eventSource.onmessage = function (event) {
        var data;
        try {
          data = JSON.parse(event.data);
        } catch (err) {
          return;
        }
        errorCount = 0;
        handleEvent(data, $assistantMsg);
        if (data.type === "done") {
          finishRun();
        }
      };

      eventSource.onerror = function () {
        errorCount += 1;
        if (!eventSource) return;
        if (errorCount >= 3) {
          if (!runFinished) {
            setAssistantError(
              $assistantMsg,
              "Lost connection to the server before the agent finished."
            );
            finishRun("Error");
          } else {
            closeEventSource();
          }
        } else if (!runFinished) {
          setStatus("Reconnecting…", "busy");
        }
      };
    }

    function submitMessage(text) {
      text = (text || "").trim();
      if (!text || busy) return;

      busy = true;
      runFinished = false;
      setStatus("Planning…", "busy");

      addMessage("user", text);
      clearActivity();
      var $assistantMsg = addAssistantPlaceholder();

      $prompt.val("");
      $prompt.prop("disabled", true);
      autoResize();
      updateComposerState();

      var requestBody = { session_id: sessionId, message: text };
      if (customApiKey) {
        requestBody.gemini_api_key = customApiKey;
      }

      $.ajax({
        url: "/api/chat",
        method: "POST",
        contentType: "application/json",
        dataType: "json",
        data: JSON.stringify(requestBody)
      })
        .done(function (res) {
          if (res && res.session_id) {
            sessionId = res.session_id;
            saveSessionId(sessionId);
          }
          if (res && res.run_id) {
            subscribeToRun(res.run_id, $assistantMsg);
          } else {
            setAssistantError($assistantMsg, "Server did not return a run id.");
            finishRun("Error");
          }
        })
        .fail(function (xhr) {
          var message = "Could not start the agent.";
          if (xhr.responseJSON && xhr.responseJSON.error) {
            message += " " + xhr.responseJSON.error;
          } else if (xhr.status) {
            message += " (HTTP " + xhr.status + ")";
          }
          setAssistantError($assistantMsg, message);
          finishRun("Error");
        });
    }

    // ----------------------------------------------------------------
    // Event wiring
    // ----------------------------------------------------------------

    $prompt.on("input", function () {
      autoResize();
      updateComposerState();
    });

    $prompt.on("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey) {
        if (event.originalEvent && event.originalEvent.isComposing) return;
        event.preventDefault();
        if (!busy) {
          submitMessage($prompt.val());
        }
      }
    });

    $("#composer").on("submit", function (event) {
      event.preventDefault();
      submitMessage($prompt.val());
    });

    $(document).on("click", ".suggestion", function () {
      if (busy) return;
      var prompt = $(this).attr("data-prompt") || "";
      $prompt.val(prompt).trigger("input");
      submitMessage(prompt);
    });

    $("#new-chat").on("click", function () {
      if (busy) return;

      var oldSessionId = sessionId;
      sessionId = makeId();
      saveSessionId(sessionId);

      $.ajax({
        url: "/api/reset",
        method: "POST",
        contentType: "application/json",
        data: JSON.stringify({ session_id: oldSessionId })
      });

      $messages.empty();
      $emptyState.show();
      clearActivity();
      $prompt.val("").prop("disabled", false);
      autoResize();
      updateComposerState();
      setStatus("Ready", "idle");
      $chatScroll.scrollTop(0);
      $prompt.trigger("focus");
    });

    // ----------------------------------------------------------------
    // Init
    // ----------------------------------------------------------------

    $.getJSON("/api/health")
      .done(function (data) {
        if (data && data.model) {
          $modelName.text(data.model);
        }
        serverKeySet = Boolean(data && data.gemini_key_set);
        updateApiKeyUI();
      })
      .fail(function () {
        $modelName.text("Server offline");
      });

    updateApiKeyUI();
    updateThemeToggle();
    autoResize();
    updateComposerState();
    $prompt.trigger("focus");

    // Exposed for lightweight render checks and debugging.
    window.SchemeSaathiRender = {
      renderStructuredAnswer: renderStructuredAnswer,
      renderMarkdown: renderMarkdown
    };
  });
})(jQuery);
