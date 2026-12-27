const layers = {
  clients: ["AI clients", "ChatGPT, native Hermes, and other authorized clients use MCP. Each client has its own grant and accesses tools within that grant."],
  control: ["Control plane", "The control plane owns identity, shared memory, schedules, execution records, and approval requests."],
  workers: ["Execution devices", "Separately enrolled devices handle browser, desktop, and development work according to availability and capability."],
  integrations: ["Integrations", "Messaging and cloud connections have scoped access. Remote integrations can run without an online execution device."],
};

const layerButtons = document.querySelectorAll("[data-layer]");
const layer = document.querySelector("#layer");
for (const button of layerButtons) {
  button.addEventListener("click", () => {
    for (const peer of layerButtons) peer.setAttribute("aria-pressed", String(peer === button));
    const [title, body] = layers[button.dataset.layer];
    const heading = document.createElement("h3");
    heading.textContent = title;
    const detail = document.createElement("p");
    detail.textContent = body;
    layer.replaceChildren(heading, detail);
  });
}

const steps = [...document.querySelectorAll(".timeline li")];
const outcomes = [
  "A client records a decision for a sample research report.",
  "A second authorized client loads the objective and the latest checkpoint.",
  "The second client marks the source review complete. The workflow revision advances from 1 to 2.",
];
const advance = document.querySelector("#advance");
const result = document.querySelector("#demo-result");
let step = 0;
steps[0].setAttribute("aria-current", "step");
advance.addEventListener("click", () => {
  steps[step].removeAttribute("aria-current");
  step = (step + 1) % steps.length;
  steps[step].setAttribute("aria-current", "step");
  result.textContent = outcomes[step];
  advance.textContent = step === steps.length - 1 ? "Replay demo" : "Next step";
});
