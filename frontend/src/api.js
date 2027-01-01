// Every call to the backend goes through here.
let role = "clerk";
export const setRole = (r) => { role = r; };

export async function api(path, { method = "GET", body, form } = {}) {
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: { "X-Role": role, ...(body && { "Content-Type": "application/json" }) },
      body: form ?? (body && JSON.stringify(body)),
    });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (response.status === 401) location.reload(); // the demo workspace expired, so start a new one
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Please try again.");
  return data;
}

const rupee = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
export const money = (v) => (v == null || v === "" ? "–" : rupee.format(v));
export const day = (v) => (v ? new Date(v).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "–");
export const STATUS = {
  reading: "Being read…", failed: "Could not be read",
  review: "Needs review", ready: "Ready to approve", waiting: "Waiting for supplier",
  approved: "Approved", exported: "Exported", rejected: "Rejected",
};
