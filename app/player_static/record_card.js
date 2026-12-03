import { node } from "./player_dom.js";
import { canChangePlayerState } from "./state.js";

export function collectFactValues(editor) {
  return [...editor.querySelectorAll(".record-fact-input")]
    .map((input) => input.value.trim())
    .filter(Boolean);
}

function _abilityText(item) {
  if (!item || typeof item !== "object") return String(item);
  return item.description ? `${item.name}：${item.description}` : String(item.name);
}

function _formatEditListValue(value) {
  const items = Array.isArray(value) ? value : [];
  return items.join(", ");
}

export function splitListValue(value) {
  return String(value || "")
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function collectAbilityValues(editor) {
  return [...editor.querySelectorAll(".record-ability-row")]
    .map((rowEl) => ({
      name: (rowEl.querySelector(".record-ability-name")?.value ?? "").trim(),
      description: (rowEl.querySelector(".record-ability-desc")?.value ?? "").trim(),
    }))
    .filter((item) => item.name);
}

export function snapshotAbilityValues(editor) {
  return JSON.stringify(collectAbilityValues(editor));
}

export function createRecordCardBuilder({
  buildCodexDisclosure,
  buildCodexOverview,
  buildCodexDetails,
  appendCodexField,
  jumpFromCodex,
  autoExpandTextarea,
  playerActionContext,
  isSaving,
  isClosing,
  setRecordsSaveBusy,
  updateDirty,
  refreshRecords,
  showToast,
}) {
  const EVENT_HOOK_KIND_LABELS = {
    auditory: "听觉", visual: "视觉", rumor: "传闻", item: "物品", environment: "环境",
  };
  const RECORD_FACT_KEYS = new Set(["public_facts", "hidden_facts"]);
  const recordsExpandedIds = new Set();

  return function buildRecordCard({
    id = null,
    title,
    statusText = "",
    statusActive = false,
    profile = null,
    metaRows = [],
    quote = null,
    pills = [],
    details = [],
    fields = [],
    editableFields = fields,
    viewFormatters = {},
    onSave,
  }) {
    const card = node("div", `record-card${profile ? " record-profile" : ""}`);
    const head = node("div", "record-card-head");

    const titleWrap = node("div", "record-card-title-wrap");
    const titleEl = node("button", "record-card-title");
    const nameEl = node("span", "record-card-name", title);
    titleEl.type = "button";
    titleEl.setAttribute("aria-controls", `record-details-${id}`);
    titleEl.append(nameEl, buildCodexDisclosure("展开"));
    titleWrap.appendChild(titleEl);
    head.appendChild(titleWrap);

    const headActions = node("div", "record-head-actions");
    const editButton = node("button", "record-edit-button", "编辑");
    editButton.type = "button";
    editButton.title = "编辑";
    editButton.setAttribute("aria-label", "编辑档案");
    headActions.appendChild(editButton);
    head.appendChild(headActions);
    card.appendChild(head);

    // 核心引语区（折叠与展开状态下均展示，保持内外一致）
    const quoteBox = node("div", "record-overview");
    quoteBox.hidden = true;
    card.appendChild(quoteBox);

    // 可折叠的内容区（属性网格、胶囊、深度详查）
    const collapsibleBody = node("div", "record-collapsible-body");
    collapsibleBody.id = `record-details-${id}`;
    const editContainer = node("div", "record-edit");
    editContainer.hidden = true;
    card.appendChild(collapsibleBody);
    card.appendChild(editContainer);

    let collapsed = !(id != null && recordsExpandedIds.has(id));
    let editing = false;

    const controls = {};
    const valueSource = {};
    const factRenderers = {};

    const syncCollapse = () => {
      card.classList.toggle("is-collapsed", collapsed);
      titleEl.setAttribute("aria-expanded", String(!collapsed));
      titleEl.querySelector(".codex-disclosure-label").textContent = collapsed ? "展开" : "收起";
      if (editing) return;
      collapsibleBody.hidden = collapsed;
      editContainer.hidden = true;
    };

    const toggleCollapse = (event) => {
      if (event.target.closest(".record-edit-button")) return;
      if (editing) return;
      collapsed = !collapsed;
      if (id != null) {
        if (collapsed) recordsExpandedIds.delete(id);
        else recordsExpandedIds.add(id);
      }
      syncCollapse();
    };
    titleEl.onclick = toggleCollapse;

    const populate = (data) => {
      fields.forEach(([key]) => { valueSource[key] = data[key]; });
      editableFields.forEach(([key]) => { valueSource[key] = data[key]; });
    };

    const appendViewField = ([key, label, isList]) => {
      const row = node("div", "codex-field");
      row.appendChild(node("span", "resource-label", label));
      const raw = valueSource[key];
      if (isList) {
        const values = Array.isArray(raw) ? raw.filter((item) => String(item).trim()) : [];
        if (values.length) {
          if (RECORD_FACT_KEYS.has(key)) {
            const factList = node("ul", "codex-fact-list");
            values.forEach((item) => factList.appendChild(node("li", "", String(item))));
            row.appendChild(factList);
          } else if (key === "known_abilities") {
            const factList = node("ul", "codex-fact-list");
            values.forEach((item) => factList.appendChild(node("li", "", _abilityText(item))));
            row.appendChild(factList);
          } else {
            const pillsWrap = node("div", "codex-pills");
            values.forEach((item) => pillsWrap.appendChild(node("span", "codex-pill pill-alias", String(item))));
            row.appendChild(pillsWrap);
          }
        } else {
          row.appendChild(node("p", "", "—"));
        }
      } else {
        const format = viewFormatters[key];
        const text = raw == null || raw === ""
          ? "—"
          : (typeof format === "function" ? format(raw) : String(raw));
        row.appendChild(node("p", "", text));
      }
      collapsibleBody.appendChild(row);
    };

    const renderView = () => {
      collapsibleBody.replaceChildren();
      quoteBox.replaceChildren();
      quoteBox.hidden = true;
      if (profile) {
        const current = { ...profile, ...valueSource };
        nameEl.textContent = current.name || title;
        quoteBox.appendChild(buildCodexOverview(current));
        quoteBox.hidden = !quoteBox.firstChild.childNodes.length;
        collapsibleBody.appendChild(buildCodexDetails(current));
        const creator = node("section", "codex-creator-details");
        for (const [key, label] of details) {
          appendCodexField(creator, label, valueSource[key]);
        }
        if (creator.childNodes.length) {
          creator.prepend(node("h3", "resource-label", "创作者资料"));
          collapsibleBody.appendChild(creator);
        }
        if (metaRows.length) {
          const metadata = node("div", "codex-record-metadata");
          for (const [label, value] of metaRows) appendCodexField(metadata, label, value);
          collapsibleBody.appendChild(metadata);
        }
        if (!quoteBox.firstChild.childNodes.length && !collapsibleBody.firstChild.childNodes.length && !creator.childNodes.length && !metaRows.length) {
          collapsibleBody.appendChild(node("p", "codex-empty", "暂无更多公开资料。"));
        }
        return;
      }

      const deadline = metaRows.find(([label]) => label === "期限")?.[1];
      if (statusText || deadline) {
        const status = node("div", "record-status-row");
        if (statusText) status.appendChild(node("span", `codex-kind-tag${statusActive ? " is-active" : ""}`, statusText));
        if (deadline) status.appendChild(node("span", "record-deadline", `期限 · ${deadline}`));
        quoteBox.appendChild(status);
        quoteBox.hidden = false;
      }
      if (quote) {
        const summary = node("section", "codex-summary");
        const quoteText = typeof quote === "object" ? quote.text : String(quote);
        const quoteSub = typeof quote === "object" ? quote.subLabel : null;
        const turnIndex = typeof quote === "object" ? quote.turnIndex : null;

        if (quoteSub || turnIndex != null) {
          const subLabelEl = node("div", "codex-summary-head");
          if (quoteSub) {
            subLabelEl.appendChild(node("span", "resource-label", quoteSub));
          }
          if (turnIndex != null) {
            const turnBtn = node("button", "codex-turn-jump-btn", `第 ${turnIndex} 回合`);
            turnBtn.type = "button";
            turnBtn.title = `点击跳转至第 ${turnIndex} 回合`;
            turnBtn.onclick = (e) => {
              e.stopPropagation();
              jumpFromCodex(turnIndex);
            };
            subLabelEl.appendChild(turnBtn);
          }
          summary.appendChild(subLabelEl);
        }
        if (quoteText) summary.appendChild(node("p", "codex-summary-text", quoteText));
        if (summary.childNodes.length) {
          quoteBox.appendChild(summary);
          quoteBox.hidden = false;
        }
      }

      const hasStructuredLayout = (metaRows && metaRows.length > 0) || (pills && pills.length > 0) || (details && details.length > 0);

      if (hasStructuredLayout) {
        // 2. 属性网格
        if (metaRows && metaRows.length > 0) {
          const metaGrid = node("div", "codex-meta-grid");
          metaRows.forEach(([k, v]) => {
            if (v == null || v === "" || k === "期限") return;
            const row = node("div", "codex-meta-row");
            row.append(
              node("span", "meta-key", k),
              node("span", "meta-val", String(v)),
            );
            metaGrid.appendChild(row);
          });
          if (metaGrid.childNodes.length > 0) {
            collapsibleBody.appendChild(metaGrid);
          }
        }

        // 3. 标签胶囊区
        if (pills && pills.length > 0) {
          const pillsWrap = node("div", "codex-pills");
          pills.forEach((p) => {
            const text = typeof p === "string" ? p : p?.text;
            const kind = typeof p === "object" ? (p?.kind || "alias") : "alias";
            if (text) {
              pillsWrap.appendChild(node("span", `codex-pill pill-${kind}`, text));
            }
          });
          if (pillsWrap.childNodes.length > 0) {
            collapsibleBody.appendChild(pillsWrap);
          }
        }

        // 4. 深度详查面板
        if (details && details.length > 0) {
          const detailsPanel = node("div", "codex-details-panel");
          details.forEach(([key, label, isList, rawVal]) => {
            if (rawVal == null || rawVal === "" || (Array.isArray(rawVal) && !rawVal.length)) return;
            const row = node("section", "codex-detail-section");
            row.appendChild(node("h3", "", label));

            if (isList === "hooks" && Array.isArray(rawVal)) {
              const list = node("div", "event-hooks-list");
              rawVal.forEach((hook) => {
                const kindLabel = EVENT_HOOK_KIND_LABELS[hook.kind] || hook.kind;
                const hookEl = node("div", `event-hook${hook.consumed ? " is-consumed" : ""}`);
                hookEl.textContent = `[${kindLabel}] ${hook.content}${hook.consumed ? "（已触发）" : ""}`;
                list.appendChild(hookEl);
              });
              row.appendChild(list);
            } else if (isList && Array.isArray(rawVal)) {
              const factList = node("ul", "codex-fact-list");
              rawVal.forEach((item) => factList.appendChild(node("li", "", String(item))));
              row.appendChild(factList);
            } else if (key === "known_abilities_detail" && Array.isArray(rawVal)) {
              const abilityList = node("div", "codex-ability-list");
              rawVal.forEach((a) => {
                const item = node("div", "codex-ability-item");
                const name = typeof a === "object" ? a.name : a;
                const desc = typeof a === "object" ? a.description : "";
                if (name) item.appendChild(node("span", "codex-pill pill-ability", name));
                if (desc) item.appendChild(node("span", "codex-ability-desc", desc));
                abilityList.appendChild(item);
              });
              row.appendChild(abilityList);
            } else {
              row.appendChild(node("p", "", String(rawVal)));
            }
            detailsPanel.appendChild(row);
          });
          if (detailsPanel.childNodes.length > 0) {
            collapsibleBody.appendChild(detailsPanel);
          }
        }
      } else {
        // 兼容旧版 fields
        for (const field of fields) {
          appendViewField(field);
        }
      }
    };

    const appendEditable = ([key, label, isList]) => {
      const row = node("div", "record-field");
      row.appendChild(node("span", "resource-label", label));
      if (isList && RECORD_FACT_KEYS.has(key)) {
        const editor = node("div", "record-fact-editor");
        editor.dataset.originalValue = JSON.stringify(valueSource[key] || []);
        const factRow = (fact) => {
          const rowEl = node("div", "record-fact-row");
          const input = document.createElement("textarea");
          input.className = "record-fact-input";
          input.rows = "1";
          input.value = fact || "";
          input.addEventListener("input", () => { updateDirty(); });
          const removeBtn = node("button", "ability-remove-btn", "×");
          removeBtn.type = "button";
          removeBtn.title = "删除该条";
          removeBtn.setAttribute("aria-label", "删除该条事实");
          removeBtn.onclick = () => { rowEl.remove(); updateDirty(); };
          rowEl.append(input, removeBtn);
          return rowEl;
        };
        const render = () => {
          editor.replaceChildren();
          (Array.isArray(valueSource[key]) ? valueSource[key] : [])
            .forEach((fact) => editor.appendChild(factRow(fact)));
          const addBtn = node("button", "text-button", "＋ 添加一条");
          addBtn.type = "button";
          addBtn.onclick = () => {
            const newRow = factRow("");
            editor.insertBefore(newRow, addBtn);
            const first = newRow.querySelector("textarea");
            if (first) first.focus();
            updateDirty();
          };
          editor.appendChild(addBtn);
        };
        render();
        controls[key] = editor;
        factRenderers[key] = render;
        row.appendChild(editor);
        editContainer.appendChild(row);
        return;
      }
      if (key === "known_abilities") {
        const editor = node("div", "record-ability-editor");
        const abilityRow = (ability) => {
          const rowEl = node("div", "record-ability-row");
          const nameInput = document.createElement("input");
          nameInput.type = "text";
          nameInput.className = "record-ability-name";
          nameInput.placeholder = "名称";
          nameInput.maxLength = 20;
          nameInput.value = ability?.name || "";
          const descInput = document.createElement("textarea");
          descInput.className = "record-ability-desc";
          descInput.rows = "1";
          descInput.placeholder = "描述（可留空）";
          descInput.maxLength = 120;
          descInput.value = ability?.description || "";
          const markInput = () => { updateDirty(); };
          nameInput.addEventListener("input", markInput);
          descInput.addEventListener("input", markInput);
          const removeBtn = node("button", "ability-remove-btn", "×");
          removeBtn.type = "button";
          removeBtn.title = "删除该能力";
          removeBtn.setAttribute("aria-label", "删除该能力");
          removeBtn.onclick = () => { rowEl.remove(); updateDirty(); };
          rowEl.append(nameInput, descInput, removeBtn);
          return rowEl;
        };
        const render = () => {
          editor.replaceChildren();
          (Array.isArray(valueSource[key]) ? valueSource[key] : [])
            .forEach((ability) => editor.appendChild(abilityRow(ability)));
          const addBtn = node("button", "text-button", "＋ 添加能力");
          addBtn.type = "button";
          addBtn.onclick = () => {
            const newRow = abilityRow({ name: "", description: "" });
            editor.insertBefore(newRow, addBtn);
            newRow.querySelector(".record-ability-name")?.focus();
            updateDirty();
          };
          editor.appendChild(addBtn);
        };
        render();
        controls[key] = editor;
        factRenderers[key] = render;
        editor.dataset.originalValue = snapshotAbilityValues(editor);
        row.appendChild(editor);
        editContainer.appendChild(row);
        return;
      }
      const control = document.createElement("textarea");
      control.rows = "1";
      control.value = isList ? _formatEditListValue(valueSource[key]) : (valueSource[key] ?? "");
      control.dataset.originalValue = control.value;
      if (isList) control.dataset.isList = "1";
      control.addEventListener("input", () => { updateDirty(); });
      row.appendChild(control);
      editContainer.appendChild(row);
      controls[key] = control;
    };

    const applySourceToControls = () => {
      for (const [key, , isList] of editableFields) {
        if (factRenderers[key]) {
          factRenderers[key]();
          if (key === "known_abilities") {
            controls[key].dataset.originalValue = snapshotAbilityValues(controls[key]);
          } else {
            controls[key].dataset.originalValue = JSON.stringify(valueSource[key] || []);
          }
          continue;
        }
        const control = controls[key];
        control.value = isList ? _formatEditListValue(valueSource[key]) : (valueSource[key] ?? "");
        control.dataset.originalValue = control.value;
      }
    };

    const renderEdit = () => {
      editContainer.replaceChildren();
      editableFields.forEach((field) => appendEditable(field));
      if (!onSave) return;

      const actions = node("div", "record-edit-actions");
      const cancelBtn = node("button", "text-button", "取消");
      const saveBtn = node("button", "text-button is-primary", "保存");
      const message = node("span", "record-edit-message");
      cancelBtn.type = "button";
      saveBtn.type = "button";

      cancelBtn.onclick = () => {
        if (isSaving()) return;
        applySourceToControls();
        message.textContent = "";
        message.className = "record-edit-message";
        updateDirty();
        switchToView();
        refreshRecords();
      };

      saveBtn.onclick = async () => {
        if (!canChangePlayerState(playerActionContext()) || isClosing()) return;
        setRecordsSaveBusy(true);
        message.textContent = "保存中…";
        message.className = "record-edit-message";
        try {
          const values = {};
          for (const [key, , isList] of editableFields) {
            const control = controls[key];
            const original = valueSource[key];
            if (factRenderers[key]) {
              const current = key === "known_abilities" ? collectAbilityValues(control) : collectFactValues(control);
              const originalList = Array.isArray(original) ? original : [];
              if (JSON.stringify(current) !== JSON.stringify(originalList)) {
                values[key] = current;
              }
            } else if (isList) {
              const current = splitListValue(control.value);
              const originalList = Array.isArray(original) ? original : [];
              if (JSON.stringify(current) !== JSON.stringify(originalList)) {
                values[key] = current;
              }
            } else if (control.value !== (original ?? "")) {
              values[key] = control.value;
            }
          }
          if (!Object.keys(values).length) {
            message.textContent = "";
            message.className = "record-edit-message";
            updateDirty();
            renderView();
            switchToView();
            showToast("没有需要保存的改动");
            return;
          }
          await onSave(values);
          Object.assign(valueSource, values);
          applySourceToControls();
          renderView();
          switchToView();
          updateDirty();
          refreshRecords();
        } catch (error) {
          message.textContent = error?.message || "保存失败";
          message.className = "record-edit-message is-error";
        } finally {
          setRecordsSaveBusy(false);
        }
      };

      actions.append(cancelBtn, saveBtn, message);
      editContainer.appendChild(actions);
    };

    const switchToEdit = () => {
      editing = true;
      collapsed = false;
      if (id != null) recordsExpandedIds.add(id);
      card.classList.remove("is-collapsed");
      titleEl.setAttribute("aria-expanded", "true");
      titleEl.querySelector(".codex-disclosure-label").textContent = "收起";
      quoteBox.hidden = true;
      collapsibleBody.hidden = true;
      editContainer.hidden = false;
      editButton.hidden = true;
      const firstControl = editContainer.querySelector("input, textarea");
      if (firstControl) firstControl.focus();
      window.requestAnimationFrame(() => {
        editContainer.querySelectorAll("textarea").forEach(autoExpandTextarea);
      });
    };

    const switchToView = () => {
      editing = false;
      editContainer.hidden = true;
      quoteBox.hidden = !quoteBox.childNodes.length;
      collapsibleBody.hidden = collapsed;
      editButton.hidden = false;
    };

    editButton.onclick = () => {
      if (!canChangePlayerState(playerActionContext())) return;
      renderEdit();
      switchToEdit();
    };

    const render = () => {
      renderView();
      if (onSave) {
        renderEdit();
      } else {
        editButton.hidden = true;
        editContainer.hidden = true;
      }
      syncCollapse();
    };

    return { card, populate, render };
  };
}
