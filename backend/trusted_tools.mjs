// This is the only extension loaded by the private Worker. It owns no external credentials.
export default function (pi) {
  const url = process.env.IA_TOOL_CHANNEL;
  const secret = process.env.IA_BRIDGE_SECRET;
  const specs = JSON.parse(process.env.IA_TOOL_SPECS);
  for (const spec of specs) {
    pi.registerTool({
      ...spec,
      label: spec.name,
      async execute(toolCallId, params, signal) {
        const response = await fetch(url, {
          method: "POST", redirect: "error",
          signal, headers: {"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
          body: JSON.stringify({id: toolCallId, name: spec.name, args: params}),
        });
        if (!response.ok) throw new Error("工具未被授权或会话已失效");
        const value = await response.json();
        if (value.error) throw new Error(value.error);
        return {content: [{type: "text", text: JSON.stringify(value.result)}], details: {}};
      }
    });
  }
}
