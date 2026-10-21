// Pipe a password on stdin; only its salted scrypt hash is emitted.
// Example: read -s pw; printf %s "$pw" | node scripts/discovery-password.mjs; unset pw
import { randomBytes, scrypt } from "node:crypto";
import { promisify } from "node:util";
let password = "";
for await (const chunk of process.stdin) {
  password += chunk;
  if (password.length > 257) throw new Error("Password must be at most 256 characters.");
}
password = password.replace(/\r?\n$/, "");
if (!password) throw new Error("Supply a password on stdin.");
const salt = randomBytes(24).toString("hex");
const key = await promisify(scrypt)(password, salt, 64);
process.stdout.write(`scrypt:${salt}:${key.toString("hex")}\n`);
