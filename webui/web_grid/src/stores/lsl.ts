// LSL state stream: switched live only while a run is active.  While idle the
// stream is configured by the form fields lsl_state / lsl_state_stream /
// lsl_state_rate and opens with the next run.

export async function setLsl(enabled: boolean): Promise<string> {
  try {
    const response = await fetch("/api/lsl", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    const data = (await response.json()) as { error?: string };
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    return "";
  } catch (err) {
    return err instanceof Error ? err.message : String(err);
  }
}
