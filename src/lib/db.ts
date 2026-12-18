import { Pool, type QueryResultRow } from "pg";

declare global {
  var __exoplanetWorldPool: Pool | undefined;
  var __exoplanetWorldSchemaReady: Promise<void> | undefined;
}

function databaseUrl() {
  const value = process.env.DATABASE_URL;
  if (!value) throw new Error("DATABASE_URL is not configured.");
  return value;
}

function pool() {
  if (global.__exoplanetWorldPool) return global.__exoplanetWorldPool;
  const instance = new Pool({
    connectionString: databaseUrl(),
    max: Number((process.env.EXOPLANET_WORLD_DATABASE_POOL_SIZE ?? process.env.EXORELAY_DATABASE_POOL_SIZE) ?? 8),
  });
  global.__exoplanetWorldPool = instance;
  return instance;
}

export function ensureSchema() {
  if (!global.__exoplanetWorldSchemaReady) {
    global.__exoplanetWorldSchemaReady = pool()
      .query(`
        CREATE TABLE IF NOT EXISTS users (
          id uuid PRIMARY KEY,
          email text NOT NULL UNIQUE,
          observer_code text,
          aavso_profile jsonb,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        -- Shown only to its owner in Settings; public pages use observer codes.
        ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name text;
        -- The email typed at the last AAVSO sign-in, kept beside the observer code. Never decides ownership.
        ALTER TABLE users ADD COLUMN IF NOT EXISTS aavso_email text;

        CREATE TABLE IF NOT EXISTS sessions (
          token_hash text PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          expires_at timestamptz NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions (user_id);

        CREATE TABLE IF NOT EXISTS jobs (
          id uuid PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          source_name text NOT NULL,
          source_size bigint NOT NULL DEFAULT 0,
          checksum_sha256 text,
          state text NOT NULL,
          progress integer NOT NULL DEFAULT 0,
          message text NOT NULL DEFAULT '',
          target text,
          telescope text,
          observed_at text,
          frame_count integer,
          artifacts jsonb NOT NULL DEFAULT '[]'::jsonb,
          quality jsonb,
          submission jsonb,
          error text,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS jobs_user_created_idx
          ON jobs (user_id, created_at DESC);
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS quality jsonb;
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS submission jsonb;
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reviewed_by text;

        CREATE TABLE IF NOT EXISTS submission_attempts (
          id uuid PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
          result text NOT NULL DEFAULT 'started',
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS submission_attempts_user_created_idx
          ON submission_attempts (user_id, created_at DESC);
      `)
      .then(() => undefined)
      .catch((error) => {
        global.__exoplanetWorldSchemaReady = undefined;
        throw error;
      });
  }
  return global.__exoplanetWorldSchemaReady;
}

export async function query<T extends QueryResultRow>(text: string, values: unknown[] = []) {
  await ensureSchema();
  return pool().query<T>(text, values);
}

export async function transaction<T>(operation: (client: Pick<import("pg").PoolClient, "query">) => Promise<T>): Promise<T> {
  await ensureSchema();
  const client = await pool().connect();
  try {
    await client.query("BEGIN");
    const result = await operation(client);
    await client.query("COMMIT");
    return result;
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}
