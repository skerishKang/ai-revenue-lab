/* Operator controls for the existing B14 registration overlay. */
(() => {
  "use strict";

  const form = document.getElementById("conversationPolicyForm");
  if (!form) return;
  const $ = (id) => document.getElementById(id);
  const grade = $("conversationPolicyGrade");
  const model = $("conversationPolicyModel");
  const toggle = $("conversationPolicySelectModel");
  const supported = $("conversationPolicySupported");
  const wire = $("conversationPolicyWire");
  const depthDefault = $("conversationPolicyDepthDefault");
  const inputDefault = $("conversationPolicyInputDefault");
  const inputMax = $("conversationPolicyInputMax");
  const depths = Array.from(form.querySelectorAll("[data-policy-depth]"));
  const labels = { off: "끔", normal: "보통", deep: "깊게" };
  const wireLabels = { effort: "호환 API · 추론 강도", level: "공급자 전용 · 추론 단계", budget: "공급자 전용 · 생각 토큰" };
  let registry;
  let busy = false;

  function activeModel() {
    return registry?.models?.find((row) => row.id === model.value);
  }

  function depthFields() {
    const previous = depthDefault.value;
    $("conversationPolicyDepthFields").hidden = !supported.checked;
    for (const choice of depths) {
      choice.disabled = !supported.checked || (wire.value === "level" && choice.value === "off");
      if (choice.disabled) choice.checked = false;
      const budgetField = form.querySelector('[data-budget-for="' + choice.value + '"]');
      if (budgetField) {
        budgetField.closest("label").hidden = !choice.checked || wire.value !== "budget";
        budgetField.required = choice.checked && wire.value === "budget";
      }
    }
    const allowed = depths.filter((choice) => choice.checked);
    depthDefault.replaceChildren(...allowed.map((choice) => new Option(labels[choice.value], choice.value)));
    if (allowed.some((choice) => choice.value === previous)) depthDefault.value = previous;
  }

  function showModel() {
    const row = activeModel();
    const policy = row?.conversation_policy?.[grade.value];
    const wires = row?.depth_wires || [];
    $("conversationPolicyDetails").hidden = !row;
    supported.checked = policy?.depth_supported === true;
    supported.disabled = !wires.length;
    wire.replaceChildren(...wires.map((item) => new Option(wireLabels[item], item)));
    if (policy?.depth_wire) wire.value = policy.depth_wire;
    for (const choice of depths) choice.checked = policy?.allowed_depths?.includes(choice.value) === true;
    for (const field of form.querySelectorAll("[data-budget-for]")) {
      field.value = policy?.depth_budgets?.[field.dataset.budgetFor] ?? "";
    }
    depthFields();
    if (policy?.depth_default) depthDefault.value = policy.depth_default;
    const administrator = grade.value === "admin";
    const ceiling = row?.input_ceilings?.[grade.value];
    $("conversationPolicyLengthFields").hidden = administrator || !ceiling;
    const note = $("conversationPolicyLimitNote");
    note.textContent = administrator
      ? "검증된 관리자는 모델의 실제 입력 한도까지 쓸 수 있습니다."
      : ceiling ? "설정 가능한 최대 " + ceiling.toLocaleString("ko-KR") + "자. 두 칸을 비우면 회원 등급표를 따릅니다."
        : "모델의 입력 한도를 확인한 뒤 길이를 설정할 수 있습니다.";
    for (const [field, value] of [[inputDefault, policy?.input_default], [inputMax, policy?.input_max]]) {
      field.disabled = administrator || !ceiling;
      field.max = ceiling ?? "";
      field.value = value ?? "";
    }
    $("conversationPolicySave").disabled = !row || busy;
  }

  function render(data) {
    registry = data;
    const previous = model.value;
    model.replaceChildren(new Option("등록된 모델 선택", ""));
    for (const row of data.models || []) {
      const label = row.display_name + (row.enabled ? "" : " (꺼짐)");
      model.add(new Option(label, row.id));
    }
    model.value = previous;
    toggle.checked = data.conversation_model_selection?.[grade.value] ?? ["max", "admin"].includes(grade.value);
    $("conversationPolicySaveGrade").disabled = busy;
    showModel();
  }

  async function save(change, button) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    const status = $("conversationPolicyResult");
    status.hidden = false;
    status.textContent = "저장 중입니다.";
    try {
      await window.PadiemB14ConversationAdminTransport.save(change);
      status.textContent = "대화 설정을 저장했습니다.";
    } catch (error) {
      status.textContent = window.PadiemB14ConversationAdminTransport.message(error);
    } finally {
      busy = false;
      $("conversationPolicySaveGrade").disabled = !registry;
      $("conversationPolicySave").disabled = !activeModel();
    }
  }

  grade.addEventListener("change", () => { if (registry) render(registry); });
  model.addEventListener("change", showModel);
  supported.addEventListener("change", () => {
    if (supported.checked && !depths.some((choice) => choice.checked)) {
      depths.find((choice) => choice.value === "normal").checked = true;
    }
    depthFields();
  });
  wire.addEventListener("change", depthFields);
  depths.forEach((choice) => choice.addEventListener("change", depthFields));
  $("conversationPolicySaveGrade").addEventListener("click", (event) => {
    if (registry) void save({ tier: grade.value, select_model: toggle.checked }, event.currentTarget);
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!activeModel()) return;
    const allowed = supported.checked ? depths.filter((choice) => choice.checked).map((choice) => choice.value) : [];
    const budgets = supported.checked && wire.value === "budget" ? Object.fromEntries(allowed.map((depth) => [
      depth, depth === "off" ? 0 : form.querySelector('[data-budget-for="' + depth + '"]').valueAsNumber,
    ])) : {};
    void save({
      tier: grade.value,
      model_id: model.value,
      policy: {
        depth_supported: supported.checked,
        depth_default: supported.checked ? depthDefault.value : null,
        allowed_depths: allowed,
        depth_wire: supported.checked ? wire.value : null,
        depth_budgets: budgets,
        input_default: inputDefault.disabled || !inputDefault.value ? null : inputDefault.valueAsNumber,
        input_max: inputMax.disabled || !inputMax.value ? null : inputMax.valueAsNumber,
      },
    }, $("conversationPolicySave"));
  });

  window.PadiemB14ConversationAdmin = Object.freeze({ render });
})();
