import { neon } from "@neondatabase/serverless";

const allowedStatuses = new Set(["valid", "revoked"]);

export function createHandler(createSql = neon) {
  return async function handler(request, response) {
    response.setHeader("Cache-Control", "no-store");

    if (request.method !== "GET") {
      response.setHeader("Allow", "GET");
      return response.status(405).json({ error: "method_not_allowed" });
    }

    const hash =
      typeof request.query?.hash === "string" ? request.query.hash : "";
    if (!/^[a-f0-9]{64}$/i.test(hash)) {
      return response.status(400).json({ error: "invalid_hash" });
    }

    if (!process.env.DATABASE_URL) {
      console.error("DATABASE_URL is not configured for certificate verification.");
      return response.status(503).json({ error: "verification_unavailable" });
    }

    try {
      const sql = createSql(process.env.DATABASE_URL);
      const rows = await sql`
        SELECT status
        FROM cert_dispatch_public_credentials
        WHERE credential_hash = ${hash.toLowerCase()}
        LIMIT 1
      `;
      const status = rows[0]?.status ?? "not_found";
      if (status !== "not_found" && !allowedStatuses.has(status)) {
        throw new Error("The credential view returned an unsupported status.");
      }
      return response.status(200).json({ status });
    } catch (error) {
      console.error("Neon credential lookup failed:", error);
      return response.status(503).json({ error: "verification_unavailable" });
    }
  };
}

export default createHandler();
