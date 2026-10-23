/* Emscripten FS bridge: filenames and bytes live on disk, science is unchanged. */
export function createDiskFilesystem(fs, store, onError = () => {}) {
  const nodes = new Map();
  const fail = number => { throw new fs.ErrnoError(number); };
  const guarded = operation => function (...args) {
    try { return operation(...args); }
    catch (error) {
      if (error instanceof fs.ErrnoError) throw error;
      store.failed = true;
      onError(error);
      fail(29); // EIO: never substitute pixels after a failed storage operation.
    }
  };
  const touch = node => store.update(node.diskId, { timestamp: Date.now() });
  const forget = node => {
    // POSIX permits a reader to finish using a file after unlink/replace.
    if (node.diskOpens) {
      store.rename(node.diskId, null, `.unlinked-${node.diskId}`);
      node.diskUnlinked = true;
    } else {
      store.remove(node.diskId);
      nodes.delete(node.diskId);
    }
  };
  function nodeFrom(entry, parent) {
    if (nodes.has(entry.id)) return nodes.get(entry.id);
    const node = fs.createNode(parent, entry.name, entry.mode, 0);
    node.diskId = entry.id;
    node.diskOpens = 0;
    node.node_ops = nodeOps;
    node.stream_ops = streamOps;
    nodes.set(entry.id, node);
    return node;
  }
  const nodeOps = Object.fromEntries(Object.entries({
    getattr(node) {
      const entry = store.entry(node.diskId);
      const size = fs.isDir(entry.mode) ? 4096 : fs.isLink(entry.mode) ? new TextEncoder().encode(entry.target).length : entry.size;
      return { dev: 1, ino: node.id, mode: entry.mode, nlink: 1, uid: 0, gid: 0, rdev: 0, size,
        atime: new Date(entry.timestamp), mtime: new Date(entry.timestamp), ctime: new Date(entry.timestamp),
        blksize: 4096, blocks: Math.ceil(size / 4096) };
    },
    setattr(node, attributes) {
      if (attributes.size !== undefined) store.truncate(node.diskId, attributes.size);
      store.update(node.diskId, attributes);
      if (attributes.mode !== undefined) node.mode = attributes.mode;
    },
    lookup(parent, name) {
      const entry = store.lookup(parent.diskId, name);
      if (!entry) fail(44);
      return nodeFrom(entry, parent);
    },
    mknod(parent, name, mode) {
      if (!fs.isFile(mode) && !fs.isDir(mode) && !fs.isLink(mode)) fail(63);
      const node = nodeFrom(store.create(parent.diskId, name, mode), parent);
      touch(parent);
      return node;
    },
    rename(node, parent, name) {
      const destination = store.lookup(parent.diskId, name);
      if (destination && destination.id !== node.diskId) {
        if (fs.isDir(destination.mode) && store.children(destination.id).length) fail(55);
        const old = nodeFrom(destination, parent);
        forget(old);
        fs.destroyNode(old);
      }
      store.rename(node.diskId, parent.diskId, name);
      touch(node.parent);
      touch(parent);
      node.parent = parent;
      node.name = name;
    },
    unlink(parent, name) {
      const node = nodeOps.lookup(parent, name);
      forget(node);
      touch(parent);
    },
    rmdir(parent, name) {
      const node = nodeOps.lookup(parent, name);
      if (store.children(node.diskId).length) fail(55);
      forget(node);
      touch(parent);
    },
    readdir(node) { return ['.', '..', ...store.children(node.diskId).map(entry => entry.name)]; },
    symlink(parent, name, target) {
      const node = nodeFrom(store.create(parent.diskId, name, 0o120777, target), parent);
      touch(parent);
      return node;
    },
    readlink(node) {
      const entry = store.entry(node.diskId);
      if (!fs.isLink(entry.mode)) fail(28);
      return entry.target;
    },
  }).map(([name, operation]) => [name, guarded(operation)]));
  const streamOps = Object.fromEntries(Object.entries({
    open(stream) { stream.node.diskOpens++; },
    dup(stream) { stream.node.diskOpens++; },
    close(stream) {
      const node = stream.node;
      node.diskOpens--;
      if (!node.diskOpens && node.diskUnlinked) {
        store.remove(node.diskId);
        nodes.delete(node.diskId);
      }
    },
    read(stream, buffer, offset, length, position) { return store.read(stream.node.diskId, buffer, offset, length, position); },
    write(stream, buffer, offset, length, position) { return store.write(stream.node.diskId, buffer, offset, length, position); },
    llseek(stream, offset, whence) {
      const position = offset + (whence === 1 ? stream.position : whence === 2 ? store.entry(stream.node.diskId).size : 0);
      if (!Number.isSafeInteger(position) || position < 0) fail(28);
      return position;
    },
    allocate(stream, offset, length) {
      store.truncate(stream.node.diskId, Math.max(store.entry(stream.node.diskId).size, offset + length));
    },
    mmap(stream, length, position, prot, flags) {
      if (!fs.isFile(stream.node.mode)) fail(43);
      // Mappings inherently occupy working memory. They never map a sequence.
      if (length > 512 * 1024 ** 2) fail(48);
      const contents = new Uint8Array(length);
      store.read(stream.node.diskId, contents, 0, length, position);
      return fs.filesystems.MEMFS.stream_ops.mmap({ node: { mode: stream.node.mode, contents } }, length, 0, prot, flags);
    },
    msync(stream, buffer, offset, length, flags) {
      if (!(flags & 2)) store.write(stream.node.diskId, buffer, 0, length, offset);
      return 0;
    },
    fsync() { store.checkpoint(); return 0; },
  }).map(([name, operation]) => [name, guarded(operation)]));
  return {
    mount() { return nodeFrom(store.entry(1), null); },
    // Exposed for integration tests and diagnostics; no file payloads are cached.
    nodes,
  };
}
