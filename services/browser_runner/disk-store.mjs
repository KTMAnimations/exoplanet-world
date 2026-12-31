//byte storage using sqlite opfs pages
export const DISK_BLOCK_BYTES = 64 * 1024;
export const DISK_SCHEMA_VERSION = 1;

const integer = value => Number.isSafeInteger(value) && value >= 0;

export class DiskStore {
  constructor(db) {
    this.db = db;
    this.transaction = false;
    this.failed = false;
    db.exec("PRAGMA foreign_keys=ON; PRAGMA temp_store=MEMORY; PRAGMA synchronous=FULL;");
    const version = db.selectValue("PRAGMA user_version");
    if (version !== 0 && version !== DISK_SCHEMA_VERSION) throw new Error("This local filesystem needs a compatible application version. Its files were preserved.");
    //larger pages for new image stores
    if (!version) db.exec("PRAGMA page_size=32768");
    db.exec(`
      PRAGMA cache_size=-8192;
      CREATE TABLE IF NOT EXISTS entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        parent INTEGER REFERENCES entries(id),
        name TEXT NOT NULL,
        mode INTEGER NOT NULL,
        size INTEGER NOT NULL DEFAULT 0 CHECK(size >= 0),
        timestamp INTEGER NOT NULL,
        target TEXT,
        UNIQUE(parent, name)
      );
      CREATE TABLE IF NOT EXISTS blocks (
        file INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        number INTEGER NOT NULL CHECK(number >= 0),
        bytes BLOB NOT NULL CHECK(length(bytes) = ${DISK_BLOCK_BYTES}),
        PRIMARY KEY(file, number)
      ) WITHOUT ROWID;
      INSERT OR IGNORE INTO entries(id,parent,name,mode,size,timestamp)
        VALUES(1,NULL,'/',16895,0,0);
      CREATE TABLE IF NOT EXISTS inspected_zip (identity TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS inspected_files (id INTEGER PRIMARY KEY);
      CREATE TRIGGER IF NOT EXISTS inspection_insert AFTER INSERT ON entries
        WHEN EXISTS(SELECT 1 FROM inspected_zip) AND NEW.parent IN inspected_files
        BEGIN DELETE FROM inspected_zip; END;
      CREATE TRIGGER IF NOT EXISTS inspection_update AFTER UPDATE ON entries
        WHEN EXISTS(SELECT 1 FROM inspected_zip) AND (OLD.id IN inspected_files OR NEW.parent IN inspected_files)
        BEGIN DELETE FROM inspected_zip; END;
      CREATE TRIGGER IF NOT EXISTS inspection_delete AFTER DELETE ON entries
        WHEN EXISTS(SELECT 1 FROM inspected_zip) AND OLD.id IN inspected_files
        BEGIN DELETE FROM inspected_zip; END;
      PRAGMA user_version=${DISK_SCHEMA_VERSION};
    `);
    //reuse statements across image blocks
    this.findEntry = db.prepare("SELECT id,parent,name,mode,size,timestamp,target FROM entries WHERE id=?");
    this.readBlocks = db.prepare("SELECT number,bytes FROM blocks WHERE file=? AND number BETWEEN ? AND ? ORDER BY number");
    this.replaceBlock = db.prepare("INSERT INTO blocks(file,number,bytes) VALUES(?,?,?) ON CONFLICT(file,number) DO UPDATE SET bytes=excluded.bytes");
  }

  //receipt commits with dataset and review
  rememberInspection(identity) {
    this.begin();
    this.db.exec("DELETE FROM inspected_zip; DELETE FROM inspected_files;");
    this.db.exec(`WITH RECURSIVE members(id) AS (
      SELECT id FROM entries WHERE parent=1 AND name IN ('dataset','observation-review.json')
      UNION ALL SELECT e.id FROM entries e JOIN members m ON e.parent=m.id
    ) INSERT INTO inspected_files SELECT id FROM members`);
    this.db.exec({sql: `INSERT INTO inspected_zip SELECT ? WHERE
      (SELECT count(*) FROM entries WHERE parent=1 AND name IN ('dataset','observation-review.json'))=2`, bind:[identity]});
  }

  hasInspection(identity) {
    return this.db.selectValue("SELECT 1 FROM inspected_zip WHERE identity=?", [identity]) === 1;
  }

  begin() {
    if (this.failed) throw new Error("The local filesystem encountered an I/O error. Reopen this observation to recover its last saved state.");
    if (!this.transaction) {
      this.db.exec("BEGIN IMMEDIATE");
      this.transaction = true;
    }
  }

  atomicFrameUpdate(append) {
    this.begin();
    try {
      this.db.exec("SAVEPOINT frame_update");
      if (append() !== true) throw new Error("Could not finish the frame checkpoint.");
      this.db.exec("RELEASE frame_update");
    } catch (error) {
      try { this.db.exec("ROLLBACK TO frame_update; RELEASE frame_update"); }
      catch {
        //sqlite can automatically roll back
        this.failed = true;
        try { this.rollback(); } catch { this.transaction = false; }
      }
      throw error;
    }
  }

  checkpoint() {
    if (this.transaction) {
      if (this.failed) {
        this.rollback();
        throw new Error("The local filesystem encountered an I/O error. Reopen this observation to recover its last saved state.");
      }
      try {
        this.db.exec("COMMIT");
        this.transaction = false;
      } catch (error) {
        this.failed = true;
        throw error;
      }
    }
  }

  rollback() {
    if (this.transaction) {
      this.db.exec("ROLLBACK");
      this.transaction = false;
    }
  }

  close() {
    try { this.rollback(); }
    finally {
      this.findEntry.finalize();
      this.readBlocks.finalize();
      this.replaceBlock.finalize();
      this.db.close();
    }
  }

  entry(id) {
    try {
      if (!this.findEntry.bind([id]).step()) throw new Error("A local filesystem entry is missing.");
      return this.findEntry.get(Object.create(null));
    } finally { this.findEntry.reset(true); }
  }

  children(parent) {
    return this.db.selectObjects("SELECT id,parent,name,mode,size,timestamp,target FROM entries WHERE parent=? ORDER BY id", [parent]);
  }

  lookup(parent, name) {
    return this.db.selectObjects("SELECT id,parent,name,mode,size,timestamp,target FROM entries WHERE parent=? AND name=?", [parent, name])[0] ?? null;
  }

  create(parent, name, mode, target = null) {
    if (!name || name.includes("/") || name === "." || name === ".." || name.includes("\0")) throw new Error("Invalid local filesystem name.");
    this.begin();
    this.db.exec({ sql: "INSERT INTO entries(parent,name,mode,timestamp,target) VALUES(?,?,?,?,?)", bind: [parent, name, mode, Date.now(), target] });
    return this.entry(this.db.selectValue("SELECT last_insert_rowid()"));
  }

  update(id, { mode, timestamp } = {}) {
    this.begin();
    if (mode !== undefined) this.db.exec({ sql: "UPDATE entries SET mode=? WHERE id=?", bind: [mode, id] });
    if (timestamp !== undefined) this.db.exec({ sql: "UPDATE entries SET timestamp=? WHERE id=?", bind: [timestamp, id] });
  }

  rename(id, parent, name) {
    this.begin();
    this.db.exec({ sql: "UPDATE entries SET parent=?,name=?,timestamp=? WHERE id=?", bind: [parent, name, Date.now(), id] });
  }

  remove(id) {
    if (id === 1) throw new Error("Cannot remove the filesystem root.");
    this.begin();
    this.db.exec({ sql: "DELETE FROM entries WHERE id=?", bind: [id] });
  }

  read(id, buffer, offset, length, position) {
    if (![offset, length, position].every(integer) || offset + length > buffer.byteLength) throw new RangeError("Invalid local file read.");
    const entry = this.entry(id);
    const count = Math.min(length, Math.max(0, entry.size - position));
    if (!count) return 0;
    const first = Math.floor(position / DISK_BLOCK_BYTES);
    const last = Math.floor((position + count - 1) / DISK_BLOCK_BYTES);
    let done = 0;
    try {
      this.readBlocks.bind([id, first, last]);
      while (this.readBlocks.step()) {
        const number = this.readBlocks.get(0), block = this.readBlocks.get(1);
        if (!integer(number) || !(block instanceof Uint8Array) || block.byteLength !== DISK_BLOCK_BYTES) throw new Error("A local file block is corrupt.");
        const start = number * DISK_BLOCK_BYTES - position;
        const destination = Math.max(0, start);
        //sparse gaps read as zeros
        if (done < destination) buffer.fill(0, offset + done, offset + destination);
        buffer.set(block.subarray(destination - start, Math.min(DISK_BLOCK_BYTES, count - start)), offset + destination);
        done = Math.min(start + DISK_BLOCK_BYTES, count);
      }
    } finally { this.readBlocks.reset(true); }
    if (done < count) buffer.fill(0, offset + done, offset + count);
    return count;
  }

  write(id, buffer, offset, length, position) {
    if (![offset, length, position].every(integer) || offset + length > buffer.byteLength || !integer(position + length)) throw new RangeError("Invalid local file write.");
    if (!length) return 0;
    this.entry(id);
    this.begin();
    let done = 0;
    try {
      while (done < length) {
        const number = Math.floor((position + done) / DISK_BLOCK_BYTES);
        const start = (position + done) % DISK_BLOCK_BYTES;
        const size = Math.min(length - done, DISK_BLOCK_BYTES - start);
        let block;
        if (!start && size === DISK_BLOCK_BYTES) block = buffer.subarray(offset + done, offset + done + size);
        else {
          block = this.db.selectValue("SELECT bytes FROM blocks WHERE file=? AND number=?", [id, number]);
          if (block === undefined) block = new Uint8Array(DISK_BLOCK_BYTES);
          if (!(block instanceof Uint8Array) || block.byteLength !== DISK_BLOCK_BYTES) throw new Error("A local file block is corrupt.");
          block.set(buffer.subarray(offset + done, offset + done + size), start);
        }
        this.replaceBlock.bind([id, number, block]).stepReset();
        done += size;
      }
      this.db.exec({ sql: "UPDATE entries SET size=max(size,?),timestamp=? WHERE id=?", bind: [position + length, Date.now(), id] });
      return length;
    } catch (error) {
      this.failed = true;
      throw error;
    } finally {
      this.replaceBlock.resetNoThrow(true);
    }
  }

  truncate(id, size) {
    if (!integer(size)) throw new RangeError("Invalid local file size.");
    const entry = this.entry(id);
    if (size === entry.size) return;
    this.begin();
    if (size < entry.size) {
      const boundary = Math.ceil(size / DISK_BLOCK_BYTES);
      this.db.exec({ sql: "DELETE FROM blocks WHERE file=? AND number>=?", bind: [id, boundary] });
      if (size % DISK_BLOCK_BYTES) {
        const number = boundary - 1;
        const block = this.db.selectValue("SELECT bytes FROM blocks WHERE file=? AND number=?", [id, number]);
        if (block !== undefined) {
          if (!(block instanceof Uint8Array) || block.byteLength !== DISK_BLOCK_BYTES) throw new Error("A local file block is corrupt.");
          block.fill(0, size % DISK_BLOCK_BYTES);
          this.db.exec({ sql: "UPDATE blocks SET bytes=? WHERE file=? AND number=?", bind: [block, id, number] });
        }
      }
    }
    this.db.exec({ sql: "UPDATE entries SET size=?,timestamp=? WHERE id=?", bind: [size, Date.now(), id] });
  }
}
