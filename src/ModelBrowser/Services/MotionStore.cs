using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace ModelBrowser.Services;

/// <summary>Metadata stored in data\motions\&lt;id&gt;\motion.json.</summary>
public sealed class MotionRecord
{
    public int Version { get; set; } = 1;
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    /// <summary>Original clip/file name; used to detect user renames during re-sync.</summary>
    public string OriginalName { get; set; } = "";
    public string SourceFile { get; set; } = "";
    public string RigId { get; set; } = "";
    public int Frames { get; set; }
    public double Duration { get; set; }
    public DateTimeOffset ImportedAt { get; set; }
    /// <summary>"p2cm" for standalone motion files, "glb" for legacy motions extracted from a model.</summary>
    public string Origin { get; set; } = "p2cm";
    public string? SourceModelId { get; set; }
    public string? SourceModelName { get; set; }
    public string? SourceSha256 { get; set; }
    /// <summary>Stable key of a legacy GLB animation ("glb|modelId|index").</summary>
    public string? LegacyKey { get; set; }
    /// <summary>P2CM payloads are stored in the mirrored GLB/Three.js coordinate space.</summary>
    public bool Mirrored { get; set; }
    /// <summary>Background music file stored beside motion.json (e.g. "bgm.mp3"); null when unbound.</summary>
    public string? BgmFile { get; set; }
    /// <summary>Original music file name shown to the user.</summary>
    public string? BgmName { get; set; }
    public long BgmBytes { get; set; }
    public DateTimeOffset? BgmUpdatedAt { get; set; }
}

public sealed class MotionImportResult
{
    public MotionRecord Motion { get; set; } = new();
    public bool Duplicate { get; set; }
}

/// <summary>
/// Independent motion library: data\motions\&lt;id&gt; holds motion.json plus a
/// normalized binary payload (motion.bin) that the viewer reads through
/// /api/motions/&lt;id&gt;/data. Supports importing PersonToCUAMotion
/// motion_*.p2cm files directly (P2CZ + P2CBONES1) and migrating body motions
/// embedded in already imported old-format CUA GLBs.
/// </summary>
public sealed class MotionStore
{
    private static readonly Regex IdRx = new(@"^\d{8}-\d{6}-[0-9a-f]{4}$", RegexOptions.Compiled);
    private const int MaxNameLen = 120;
    private const int MaxFrames = 18001;
    private const int MaxScalars = 5120;
    private const long MaxValues = 16_777_216;
    public const long MaxBgmBytes = 200L * 1024 * 1024;
    private static readonly string[] BgmExtensions = { ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".weba" };

    /// <summary>Recorded body bones in PersonToCUAMotion channel order (67).</summary>
    private static readonly string[] CanonicalBones =
    {
        "hip", "abdomen", "pelvis", "abdomen2", "lThigh", "rThigh", "chest", "lShin", "rShin",
        "lCollar", "lFoot", "neck", "rCollar", "rFoot", "head", "lShldr", "lToe", "rShldr", "rToe",
        "lBigToe", "lForeArm", "lSmallToe1", "lSmallToe2", "lSmallToe3", "lSmallToe4",
        "rBigToe", "rForeArm", "rSmallToe1", "rSmallToe2", "rSmallToe3", "rSmallToe4",
        "lHand", "rHand", "lCarpal1", "lCarpal2", "lThumb1", "rCarpal1", "rCarpal2", "rThumb1",
        "lIndex1", "lMid1", "lPinky1", "lRing1", "lThumb2",
        "rIndex1", "rMid1", "rPinky1", "rRing1", "rThumb2",
        "lIndex2", "lMid2", "lPinky2", "lRing2", "lThumb3",
        "rIndex2", "rMid2", "rPinky2", "rRing2", "rThumb3",
        "lIndex3", "lMid3", "lPinky3", "lRing3",
        "rIndex3", "rMid3", "rPinky3", "rRing3",
    };

    private sealed class MotionData
    {
        public string Name = "";
        public string[] BoneNames = Array.Empty<string>();
        public float[] Times = Array.Empty<float>();
        public float[] RestHip = new float[3];
        public float[] HipPos = Array.Empty<float>();
        public float[][] Rots = Array.Empty<float[]>();
        /// <summary>Source bind-pose world rotations per bone; null for motions without a known source rest pose.</summary>
        public float[][]? RestRots;
        public int Frames => Times.Length;
    }

    private sealed class CacheEntry
    {
        public long Length;
        public DateTime LastWriteUtc;
        public MotionData Data = new();
    }

    private readonly string _root;
    private readonly string _syncPath;
    private readonly LibraryStore _library;
    private readonly GlbMotionStore _legacy;
    private readonly Action<string>? _log;
    private readonly object _gate = new();
    private readonly Dictionary<string, CacheEntry> _cache = new(StringComparer.Ordinal);
    private readonly Dictionary<string, string> _synced = new(StringComparer.Ordinal);

    public string Root => _root;

    public MotionStore(string dataRoot, LibraryStore library, Action<string>? log = null)
    {
        _root = Path.Combine(Path.GetFullPath(dataRoot), "motions");
        _syncPath = Path.Combine(_root, ".sync.json");
        _library = library;
        _legacy = new GlbMotionStore(library);
        _log = log;
        Directory.CreateDirectory(_root);
        try
        {
            if (File.Exists(_syncPath))
            {
                var map = System.Text.Json.JsonSerializer.Deserialize<Dictionary<string, string>>(
                    File.ReadAllText(_syncPath, Encoding.UTF8), AtomicFile.JsonRead);
                if (map != null)
                    foreach (var kv in map) _synced[kv.Key] = kv.Value;
            }
        }
        catch (Exception ex)
        {
            _log?.Invoke("read motion sync state failed: " + ex.Message);
        }
        try { NormalizeLegacyP2cmMotions(); }
        catch (Exception ex) { _log?.Invoke("normalize legacy p2cm motions failed: " + ex.Message); }
    }

    public static bool IsValidId(string? id) => !string.IsNullOrEmpty(id) && IdRx.IsMatch(id);

    private string DirOf(string id) => Path.Combine(_root, id);
    private string RecordPath(string id) => Path.Combine(DirOf(id), "motion.json");
    private string PayloadPath(string id) => Path.Combine(DirOf(id), "motion.bin");

    // ------------------------------------------------------------------ API --

    public List<MotionRecord> ListAll()
    {
        var list = new List<MotionRecord>();
        foreach (var dir in Directory.EnumerateDirectories(_root))
        {
            var id = Path.GetFileName(dir);
            if (!IdRx.IsMatch(id)) continue;
            var rec = ReadRecord(id);
            if (rec != null) list.Add(rec);
        }
        list.Sort((a, b) => b.ImportedAt.CompareTo(a.ImportedAt));
        return list;
    }

    public MotionRecord? Get(string id)
    {
        if (!IsValidId(id)) return null;
        return ReadRecord(id);
    }

    public MotionRecord? Rename(string id, string? rawName)
    {
        if (!IsValidId(id)) return null;
        var name = (rawName ?? "").Trim();
        if (name.Length == 0 || name.Length > MaxNameLen)
            throw new ArgumentException("名称长度需在 1~" + MaxNameLen + " 个字符之间");
        if (name.Any(char.IsControl))
            throw new ArgumentException("名称包含控制字符");
        lock (_gate)
        {
            var rec = ReadRecord(id);
            if (rec == null) return null;
            rec.Name = name;
            AtomicFile.WriteJson(RecordPath(id), rec);
            return rec;
        }
    }

    public bool Delete(string id, out string error)
    {
        error = "";
        if (!IsValidId(id)) { error = "动作 id 无效"; return false; }
        var dir = DirOf(id);
        if (!Directory.Exists(dir)) { error = "动作不存在"; return false; }
        if (!RecycleBin.TryMoveToRecycleBin(dir, out error)) return false;
        if (Directory.Exists(dir))
        {
            error = "送入回收站后目录仍存在，请检查文件占用或权限";
            return false;
        }
        lock (_gate) _cache.Remove(id);
        _log?.Invoke("motion deleted " + id);
        return true;
    }

    /// <summary>Store a bound background music file for a motion, replacing any previous one.</summary>
    public MotionRecord? SetBgm(string id, string? originalName, Stream content, long declaredLength)
    {
        if (!IsValidId(id)) return null;
        var cleanName = Path.GetFileName((originalName ?? "").Trim());
        if (string.IsNullOrWhiteSpace(cleanName)) cleanName = "音乐";
        var ext = Path.GetExtension(cleanName).ToLowerInvariant();
        if (!BgmExtensions.Contains(ext))
            throw new ArgumentException("仅支持常见音乐格式（mp3 / wav / ogg / m4a / aac / flac / opus）");
        if (declaredLength > MaxBgmBytes)
            throw new ArgumentException("音乐文件过大（上限 200 MB）");
        lock (_gate)
        {
            var rec = ReadRecord(id);
            if (rec == null) return null;
            var dir = DirOf(id);
            Directory.CreateDirectory(dir);
            var fileName = "bgm" + ext;
            var tmp = Path.Combine(dir, "bgm.upload.tmp");
            long written = 0;
            try
            {
                using (var fs = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None, 64 * 1024, FileOptions.Asynchronous))
                {
                    var buf = new byte[64 * 1024];
                    int n;
                    while ((n = content.Read(buf, 0, buf.Length)) > 0)
                    {
                        written += n;
                        if (written > MaxBgmBytes)
                            throw new ArgumentException("音乐文件过大（上限 200 MB）");
                        fs.Write(buf, 0, n);
                    }
                }
                if (written <= 0) throw new ArgumentException("音乐文件为空");
                var oldFile = rec.BgmFile;
                File.Move(tmp, Path.Combine(dir, fileName), true);
                if (!string.IsNullOrEmpty(oldFile) &&
                    !string.Equals(oldFile, fileName, StringComparison.OrdinalIgnoreCase))
                {
                    try
                    {
                        var oldPath = Path.Combine(dir, Path.GetFileName(oldFile));
                        if (File.Exists(oldPath)) File.Delete(oldPath);
                    }
                    catch (Exception ex)
                    {
                        _log?.Invoke("delete old bgm failed " + id + ": " + ex.Message);
                    }
                }
                rec.BgmFile = fileName;
                rec.BgmName = cleanName;
                rec.BgmBytes = written;
                rec.BgmUpdatedAt = DateTimeOffset.Now;
                AtomicFile.WriteJson(RecordPath(id), rec);
                _log?.Invoke("motion bgm set " + id + " name=\"" + cleanName + "\" bytes=" + written);
                return rec;
            }
            catch
            {
                try { if (File.Exists(tmp)) File.Delete(tmp); } catch { /* ignore */ }
                throw;
            }
        }
    }

    /// <summary>Remove the bound background music of a motion.</summary>
    public MotionRecord? ClearBgm(string id)
    {
        if (!IsValidId(id)) return null;
        lock (_gate)
        {
            var rec = ReadRecord(id);
            if (rec == null) return null;
            var oldFile = rec.BgmFile;
            rec.BgmFile = null;
            rec.BgmName = null;
            rec.BgmBytes = 0;
            rec.BgmUpdatedAt = null;
            if (!string.IsNullOrEmpty(oldFile))
            {
                try
                {
                    var path = Path.Combine(DirOf(id), Path.GetFileName(oldFile));
                    if (File.Exists(path)) File.Delete(path);
                }
                catch (Exception ex)
                {
                    _log?.Invoke("delete bgm failed " + id + ": " + ex.Message);
                }
            }
            AtomicFile.WriteJson(RecordPath(id), rec);
            _log?.Invoke("motion bgm cleared " + id);
            return rec;
        }
    }

    /// <summary>Resolve the on-disk background music file of a motion for HTTP streaming.</summary>
    public (string Path, string Mime, string FileName)? GetBgm(string id)
    {
        if (!IsValidId(id)) return null;
        var rec = ReadRecord(id);
        if (rec == null || string.IsNullOrEmpty(rec.BgmFile)) return null;
        var safeName = Path.GetFileName(rec.BgmFile);
        if (string.IsNullOrEmpty(safeName)) return null;
        var full = Path.Combine(DirOf(id), safeName);
        if (!File.Exists(full)) return null;
        return (full, AudioMimeFor(safeName), safeName);
    }

    private static string AudioMimeFor(string fileName) => Path.GetExtension(fileName).ToLowerInvariant() switch
    {
        ".mp3" => "audio/mpeg",
        ".wav" => "audio/wav",
        ".ogg" => "audio/ogg",
        ".m4a" => "audio/mp4",
        ".aac" => "audio/aac",
        ".flac" => "audio/flac",
        ".opus" => "audio/ogg",
        ".weba" => "audio/webm",
        _ => "application/octet-stream",
    };

    public object GetPayload(string id)
    {
        var rec = Get(id) ?? throw new KeyNotFoundException("动作不存在");
        var data = LoadData(rec);
        var bones = new Dictionary<string, object>(StringComparer.Ordinal);
        for (var i = 0; i < data.BoneNames.Length; i++)
        {
            var bn = data.BoneNames[i];
            var entry = new Dictionary<string, object>(StringComparer.Ordinal) { ["rot"] = data.Rots[i] };
            if (data.RestRots != null && data.RestRots[i] != null) entry["rest"] = data.RestRots[i];
            if (bn == "hip") entry["pos"] = data.HipPos;
            bones[bn] = entry;
        }
        return new
        {
            id = rec.Id,
            name = rec.Name,
            times = data.Times,
            restHip = data.RestHip,
            bones,
        };
    }

    // --------------------------------------------------------------- import --

    /// <summary>Import a standalone PersonToCUAMotion .p2cm file (P2CZ + P2CBONES1).</summary>
    public MotionImportResult ImportP2cm(string sourcePath)
    {
        if (!File.Exists(sourcePath)) throw new FileNotFoundException("动作文件不存在：" + sourcePath);
        var bytes = File.ReadAllBytes(sourcePath);
        var sha = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();
        lock (_gate)
        {
            foreach (var r in ListAll())
            {
                if (string.Equals(r.SourceSha256, sha, StringComparison.OrdinalIgnoreCase))
                    return new MotionImportResult { Motion = r, Duplicate = true };
            }
        }
        var parsed = ParseP2cm(bytes, Path.GetFileName(sourcePath), mirror: true);
        var data = new MotionData
        {
            Name = parsed.Name,
            BoneNames = CanonicalBones,
            Times = parsed.Times,
            RestHip = parsed.RestHip,
            HipPos = parsed.HipPos,
            Rots = parsed.Rots,
        };
        lock (_gate)
        {
            var rec = new MotionRecord
            {
                Id = NewIdLocked(),
                Name = parsed.Name,
                OriginalName = parsed.Name,
                SourceFile = Path.GetFileName(sourcePath),
                RigId = parsed.RigId,
                Frames = parsed.Times.Length,
                Duration = Math.Round(parsed.Times[^1], 4),
                ImportedAt = DateTimeOffset.Now,
                Origin = "p2cm",
                SourceSha256 = sha,
                Mirrored = true,
            };
            SaveMotion(rec, data);
            _log?.Invoke("motion imported " + rec.Id + " \"" + rec.Name + "\" frames=" + rec.Frames +
                         " dur=" + rec.Duration.ToString("F3") + " file=" + rec.SourceFile);
            return new MotionImportResult { Motion = rec, Duplicate = false };
        }
    }

    /// <summary>
    /// Pull body-bone animations embedded in a model GLB into the motion library
    /// so motions stay available even if the model is deleted later. Existing
    /// legacy entries for the same clip index are refreshed in place.
    /// </summary>
    public void SyncModelMotions(string modelId, string modelName)
    {
        if (!LibraryStore.IsValidId(modelId)) return;
        var summary = _library.GetSummary(modelId);
        if (summary == null || !string.Equals(summary.SourceType, "p2c", StringComparison.OrdinalIgnoreCase)) return;
        var glbPath = _library.GetGlbPath(modelId);
        if (!File.Exists(glbPath)) return;
        var sig = "v2|" + (!string.IsNullOrEmpty(summary.Glb?.Sha256)
            ? "sha:" + summary.Glb!.Sha256
            : "file:" + new FileInfo(glbPath).Length + ":" + File.GetLastWriteTimeUtc(glbPath).Ticks);
        lock (_gate)
        {
            if (_synced.TryGetValue(modelId, out var prev) && prev == sig) return;
        }

        List<MotionClipInfo> clips;
        try { clips = _legacy.ListForModel(modelId, modelName); }
        catch (Exception ex) { _log?.Invoke("motion sync list failed " + modelId + ": " + ex.Message); return; }
        if (clips.Count == 0)
        {
            MarkSynced(modelId, sig);
            return;
        }

        var created = 0;
        var updated = 0;
        foreach (var clip in clips)
        {
            GlbMotionData src;
            try { src = _legacy.ReadMotion(modelId, clip.Index); }
            catch (Exception ex)
            {
                _log?.Invoke("motion sync skip " + modelId + "#" + clip.Index + ": " + ex.Message);
                continue;
            }
            var rots = new float[CanonicalBones.Length][];
            var rests = new float[CanonicalBones.Length][];
            var complete = true;
            for (var i = 0; i < CanonicalBones.Length; i++)
            {
                var bn = CanonicalBones[i];
                if (!src.Rotations.TryGetValue(bn, out var q) || q.Length != src.Times.Length * 4)
                {
                    complete = false;
                    break;
                }
                rots[i] = q;
                rests[i] = src.RestRotations.TryGetValue(bn, out var rq) && rq.Length == 4
                    ? rq
                    : new float[] { 0f, 0f, 0f, 1f };
            }
            if (!complete || src.HipPos.Length != src.Times.Length * 3)
            {
                _log?.Invoke("motion sync skip incomplete clip " + modelId + "#" + clip.Index);
                continue;
            }
            var clipName = TrimName(string.IsNullOrWhiteSpace(src.Name) ? clip.Name : src.Name,
                "动作 " + (clip.Index + 1));
            var data = new MotionData
            {
                Name = clipName,
                BoneNames = CanonicalBones,
                Times = src.Times,
                RestHip = src.RestHip,
                HipPos = src.HipPos,
                Rots = rots,
                RestRots = rests,
            };
            var key = "glb|" + modelId + "|" + clip.Index;
            lock (_gate)
            {
                var existing = ListAll().FirstOrDefault(r => r.LegacyKey == key);
                if (existing != null)
                {
                    if (existing.Name == existing.OriginalName) existing.Name = clipName;
                    else data.Name = existing.Name;
                    existing.OriginalName = clipName;
                    existing.SourceFile = "model.glb";
                    existing.SourceModelId = modelId;
                    existing.SourceModelName = modelName;
                    existing.Frames = src.Times.Length;
                    existing.Duration = Math.Round(src.Times[^1], 4);
                    existing.Origin = "glb";
                    SaveMotion(existing, data);
                    updated++;
                }
                else
                {
                    var rec = new MotionRecord
                    {
                        Id = NewIdLocked(),
                        Name = clipName,
                        OriginalName = clipName,
                        SourceFile = "model.glb",
                        RigId = "",
                        Frames = src.Times.Length,
                        Duration = Math.Round(src.Times[^1], 4),
                        ImportedAt = DateTimeOffset.Now,
                        Origin = "glb",
                        SourceModelId = modelId,
                        SourceModelName = modelName,
                        LegacyKey = key,
                        Mirrored = true,
                    };
                    SaveMotion(rec, data);
                    created++;
                }
            }
        }
        MarkSynced(modelId, sig);
        if (created + updated > 0)
            _log?.Invoke("motion sync " + modelId + " (" + modelName + "): created=" + created + " updated=" + updated);
    }

    private void MarkSynced(string modelId, string sig)
    {
        lock (_gate)
        {
            _synced[modelId] = sig;
            try { AtomicFile.WriteJson(_syncPath, _synced); }
            catch (Exception ex) { _log?.Invoke("write motion sync state failed: " + ex.Message); }
        }
    }

    /// <summary>One-time migration of motions embedded in previously imported models.</summary>
    public void MigrateLegacyModels()
    {
        List<ModelSummary> models;
        try { models = _library.ListAll(); }
        catch { return; }
        var totalCreated = 0;
        var totalUpdated = 0;
        foreach (var m in models)
        {
            if (!string.Equals(m.SourceType, "p2c", StringComparison.OrdinalIgnoreCase)) continue;
            try
            {
                var before = CountMotionsForModel(m.Id);
                SyncModelMotions(m.Id, m.Name);
                var after = CountMotionsForModel(m.Id);
                if (after > before) totalCreated += after - before;
                else if (after == before && after > 0) totalUpdated += 0; // logged inside
            }
            catch (Exception ex)
            {
                _log?.Invoke("motion migrate failed " + m.Id + ": " + ex.Message);
            }
        }
        if (totalCreated > 0) _log?.Invoke("motion migrate done created=" + totalCreated);
    }

    private int CountMotionsForModel(string modelId) =>
        ListAll().Count(r => r.Origin == "glb" && r.SourceModelId == modelId);

    /// <summary>
    /// Older standalone p2cm imports stored raw VaM world transforms, but every
    /// GLB model in the viewer uses the exporter's mirrored space (--mirror-x,
    /// enabled by default). Mirror existing payloads once in place.
    /// </summary>
    private void NormalizeLegacyP2cmMotions()
    {
        var fixedCount = 0;
        foreach (var rec in ListAll())
        {
            if (rec.Origin != "p2cm" || rec.Mirrored) continue;
            var data = LoadData(rec);
            for (var i = 0; i < data.HipPos.Length; i += 3) data.HipPos[i] = -data.HipPos[i];
            data.RestHip[0] = -data.RestHip[0];
            foreach (var q in data.Rots)
            {
                for (var i = 0; i < q.Length; i += 4)
                {
                    q[i + 1] = -q[i + 1];
                    q[i + 2] = -q[i + 2];
                }
            }
            rec.Mirrored = true;
            SaveMotion(rec, data);
            fixedCount++;
        }
        if (fixedCount > 0) _log?.Invoke("normalized legacy p2cm motions: " + fixedCount);
    }

    // -------------------------------------------------------------- helpers --

    private MotionRecord? ReadRecord(string id)
    {
        var path = RecordPath(id);
        if (!File.Exists(path)) return null;
        try
        {
            var rec = System.Text.Json.JsonSerializer.Deserialize<MotionRecord>(
                File.ReadAllText(path, Encoding.UTF8), AtomicFile.JsonRead);
            if (rec == null) return null;
            rec.Id = id;
            if (string.IsNullOrWhiteSpace(rec.OriginalName)) rec.OriginalName = rec.Name;
            return rec;
        }
        catch (Exception ex)
        {
            _log?.Invoke("read motion.json failed " + id + ": " + ex.Message);
            return null;
        }
    }

    private string NewIdLocked()
    {
        for (var i = 0; i < 30; i++)
        {
            var id = DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-" +
                     Convert.ToHexString(RandomNumberGenerator.GetBytes(2)).ToLowerInvariant();
            if (!Directory.Exists(DirOf(id))) return id;
            Thread.Sleep(15);
        }
        return DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-" + Guid.NewGuid().ToString("N")[..4];
    }

    private static string TrimName(string? raw, string fallback)
    {
        var n = (raw ?? "").Trim();
        if (n.Length == 0) n = fallback;
        if (n.Length > MaxNameLen) n = n[..MaxNameLen];
        return n;
    }

    private void SaveMotion(MotionRecord rec, MotionData data)
    {
        var dir = DirOf(rec.Id);
        Directory.CreateDirectory(dir);
        WritePayload(Path.Combine(dir, "motion.bin"), data);
        AtomicFile.WriteJson(Path.Combine(dir, "motion.json"), rec);
        _cache.Remove(rec.Id);
    }

    private MotionData LoadData(MotionRecord rec)
    {
        var path = PayloadPath(rec.Id);
        var fi = new FileInfo(path);
        if (!fi.Exists) throw new FileNotFoundException("动作数据文件不存在");
        lock (_gate)
        {
            if (_cache.TryGetValue(rec.Id, out var hit) &&
                hit.Length == fi.Length && hit.LastWriteUtc == fi.LastWriteTimeUtc)
                return hit.Data;
        }
        var data = ReadPayload(path, rec.Name);
        lock (_gate)
        {
            _cache[rec.Id] = new CacheEntry
            {
                Length = fi.Length,
                LastWriteUtc = fi.LastWriteTimeUtc,
                Data = data,
            };
        }
        return data;
    }

    // ---------------------------------------------------- motion.bin format --
    // "MBMOT001" | i32 boneCount | i32 frames | f32 times[frames] |
    // f32 restHip[3] | f32 hipPos[frames*3] |
    // boneCount × { i32 nameLen | utf8 name | f32 rot[frames*4] }
    // "MBMOT002" inserts f32 restRot[boneCount*4] between hipPos and channels
    // (source bind-pose world rotation per bone, used for delta retargeting).

    private static void WritePayload(string path, MotionData data)
    {
        var frames = data.Times.Length;
        var dir = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(dir);
        var tmp = path + ".tmp";
        var hasRest = data.RestRots != null && data.RestRots.Length == data.BoneNames.Length;
        using (var fs = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None, 64 * 1024))
        using (var bw = new BinaryWriter(fs, Encoding.UTF8, leaveOpen: false))
        {
            bw.Write(Encoding.ASCII.GetBytes(hasRest ? "MBMOT002" : "MBMOT001"));
            bw.Write(data.BoneNames.Length);
            bw.Write(frames);
            for (var i = 0; i < frames; i++) bw.Write(data.Times[i]);
            for (var i = 0; i < 3; i++) bw.Write(data.RestHip[i]);
            var hipLen = frames * 3;
            for (var i = 0; i < hipLen; i++) bw.Write(data.HipPos[i]);
            if (hasRest)
            {
                for (var b = 0; b < data.BoneNames.Length; b++)
                {
                    var rq = data.RestRots![b];
                    for (var k = 0; k < 4; k++) bw.Write(rq[k]);
                }
            }
            for (var b = 0; b < data.BoneNames.Length; b++)
            {
                var nb = Encoding.UTF8.GetBytes(data.BoneNames[b]);
                bw.Write(nb.Length);
                bw.Write(nb);
                var q = data.Rots[b];
                for (var i = 0; i < frames * 4; i++) bw.Write(q[i]);
            }
            bw.Flush();
        }
        File.Move(tmp, path, overwrite: true);
    }

    private static MotionData ReadPayload(string path, string fallbackName)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 64 * 1024);
        using var br = new BinaryReader(fs, Encoding.UTF8, leaveOpen: false);
        var magic = br.ReadBytes(8);
        if (magic.Length != 8 || magic[0] != (byte)'M' || magic[1] != (byte)'B' || magic[2] != (byte)'M' ||
            magic[3] != (byte)'O' || magic[4] != (byte)'T' || magic[5] != (byte)'0' || magic[6] != (byte)'0' ||
            (magic[7] != (byte)'1' && magic[7] != (byte)'2'))
            throw new InvalidDataException("动作数据文件格式无效");
        var hasRest = magic[7] == (byte)'2';
        var nb = br.ReadInt32();
        var frames = br.ReadInt32();
        if (nb <= 0 || nb > 512 || frames < 2 || frames > MaxFrames)
            throw new InvalidDataException("动作数据文件头无效");
        if (fs.Length < 20L + (long)frames * nb * 16L)
            throw new InvalidDataException("动作数据文件不完整");
        var times = new float[frames];
        for (var i = 0; i < frames; i++) times[i] = br.ReadSingle();
        var rest = new float[3];
        for (var i = 0; i < 3; i++) rest[i] = br.ReadSingle();
        var hip = new float[frames * 3];
        for (var i = 0; i < hip.Length; i++) hip[i] = br.ReadSingle();
        float[][]? restRots = null;
        if (hasRest)
        {
            restRots = new float[nb][];
            for (var b = 0; b < nb; b++)
            {
                var rq = new float[4];
                for (var k = 0; k < 4; k++) rq[k] = br.ReadSingle();
                restRots[b] = rq;
            }
        }
        var names = new string[nb];
        var rots = new float[nb][];
        for (var b = 0; b < nb; b++)
        {
            var nl = br.ReadInt32();
            if (nl < 1 || nl > 64) throw new InvalidDataException("动作数据骨骼名称无效");
            names[b] = Encoding.UTF8.GetString(br.ReadBytes(nl));
            var q = new float[frames * 4];
            for (var i = 0; i < q.Length; i++) q[i] = br.ReadSingle();
            rots[b] = q;
        }
        return new MotionData
        {
            Name = fallbackName,
            BoneNames = names,
            Times = times,
            RestHip = rest,
            HipPos = hip,
            Rots = rots,
            RestRots = restRots,
        };
    }

    // ---------------------------------------------------- P2CZ / P2CBONES1 --

    private sealed class ParsedMotion
    {
        public string RigId = "";
        public string Name = "";
        public float[] Times = Array.Empty<float>();
        public float[] RestHip = new float[3];
        public float[] HipPos = Array.Empty<float>();
        public float[][] Rots = Array.Empty<float[]>();
    }

    private static ParsedMotion ParseP2cm(byte[] raw, string fileName, bool mirror)
    {
        var data = UnpackPacked(raw);
        if (data.Length < 12) throw new InvalidDataException("动作文件过短");
        unchecked
        {
            uint h = 2166136261;
            for (var i = 0; i < data.Length - 4; i++)
            {
                h ^= data[i];
                h *= 16777619;
            }
            var want = BinaryPrimitives.ReadUInt32LittleEndian(data.AsSpan(data.Length - 4));
            if (h != want) throw new InvalidDataException("动作文件校验和不匹配");
        }
        var r = new Br(data, 0, data.Length - 4);
        var wrapper = r.Str();
        if (wrapper != "P2CMOTIONFILE1") throw new InvalidDataException("不支持的动作封装格式：" + wrapper);
        var n = r.I32();
        if (n < 0 || r.Pos + n != r.Len) throw new InvalidDataException("动作负载长度不匹配");
        var payload = data.AsSpan(r.Pos, n).ToArray();
        var m = new Br(payload, 0, payload.Length);
        var fmt = m.Str();
        if (fmt != "P2CBONES1") throw new InvalidDataException("不支持的动作格式：" + fmt);
        var rigId = m.Str();
        var name = m.Str();
        var frames = m.I32();
        var scalars = m.I32();
        if (frames < 2 || frames > MaxFrames)
            throw new InvalidDataException("动作帧数无效（" + frames + "）");
        if (scalars < 10 || scalars > MaxScalars || scalars % 10 != 0)
            throw new InvalidDataException("动作通道数无效（" + scalars + "）");
        if (scalars != CanonicalBones.Length * 10)
            throw new InvalidDataException("动作通道数不符合旧格式 CUA 身体骨骼（需要 " + (CanonicalBones.Length * 10) +
                                           "，实际 " + scalars + "）");
        if ((long)frames * scalars > MaxValues)
            throw new InvalidDataException("动作数据过大");

        var times = new float[frames];
        for (var i = 0; i < frames; i++) times[i] = m.F32();
        for (var i = 0; i < frames; i++)
        {
            if (!float.IsFinite(times[i])) throw new InvalidDataException("动作时间戳包含无效数值");
            if (i == 0) { if (times[i] < 0 || times[i] > 0.001f) throw new InvalidDataException("动作时间戳需从 0 开始"); }
            else if (times[i] <= times[i - 1]) throw new InvalidDataException("动作时间戳不是递增");
            if (times[i] > 3600f) throw new InvalidDataException("动作时长超出限制");
        }

        var hip = new float[frames * 3];
        var rots = new float[CanonicalBones.Length][];
        for (var b = 0; b < rots.Length; b++) rots[b] = new float[frames * 4];

        for (var k = 0; k < scalars; k++)
        {
            var bi = k / 10;
            var off = k % 10;
            var mode = m.U8();
            if (mode > 1) throw new InvalidDataException("不支持的动作通道模式：" + mode);
            if (mode == 1)
            {
                var v = m.F32();
                ApplyChannel(hip, rots, bi, off, frames, v, -1);
            }
            else
            {
                for (var f = 0; f < frames; f++)
                {
                    var v = m.F32();
                    if (!float.IsFinite(v)) throw new InvalidDataException("动作数据包含无效数值");
                    ApplyChannel(hip, rots, bi, off, frames, v, f);
                }
            }
        }
        if (m.Pos != m.Len) throw new InvalidDataException("动作负载有尾随数据");
        for (var i = 0; i < hip.Length; i++)
            if (!float.IsFinite(hip[i])) throw new InvalidDataException("动作髋部位移包含无效数值");

        if (mirror)
        {
            // Match p2c_to_glb._build_animations(..., mirror=True): GLB models and
            // their embedded motions live in this mirrored (X-flipped) space.
            for (var i = 0; i < hip.Length; i += 3) hip[i] = -hip[i];
            for (var b = 0; b < rots.Length; b++)
            {
                var q = rots[b];
                for (var i = 0; i < q.Length; i += 4)
                {
                    q[i + 1] = -q[i + 1];
                    q[i + 2] = -q[i + 2];
                }
            }
        }
        var rest = new[] { hip[0], hip[1], hip[2] };
        var motionName = (name ?? "").Trim();
        if (motionName.Length == 0)
        {
            motionName = fileName;
            if (motionName.EndsWith(".p2cm", StringComparison.OrdinalIgnoreCase))
                motionName = motionName[..^5];
            if (motionName.StartsWith("motion_", StringComparison.OrdinalIgnoreCase))
                motionName = motionName[7..];
        }
        return new ParsedMotion
        {
            RigId = rigId,
            Name = TrimName(motionName, "动作"),
            Times = times,
            RestHip = rest,
            HipPos = hip,
            Rots = rots,
        };
    }

    private static void ApplyChannel(float[] hip, float[][] rots, int boneIdx, int off, int frames, float v, int frame)
    {
        if (boneIdx == 0 && off < 3)
        {
            if (frame < 0) for (var f = 0; f < frames; f++) hip[f * 3 + off] = v;
            else hip[frame * 3 + off] = v;
            return;
        }
        if (off >= 3 && off <= 6)
        {
            var q = rots[boneIdx];
            var qi = off - 3;
            if (frame < 0) for (var f = 0; f < frames; f++) q[f * 4 + qi] = v;
            else q[frame * 4 + qi] = v;
        }
        // off >= 7 are scale channels (always 1 in recordings) kept out of the payload.
    }

    private static byte[] UnpackPacked(byte[] data)
    {
        if (data.Length < 4 || data[0] != (byte)'P' || data[1] != (byte)'2' || data[2] != (byte)'C' ||
            data[3] != (byte)'Z')
            return data;
        if (data.Length < 16) throw new InvalidDataException("P2CZ 头不完整");
        var version = BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(4));
        var size = BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(8));
        var blocks = BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(12));
        if (version != 1) throw new InvalidDataException("不支持的 P2CZ 版本：" + version);
        if (size < 0 || size > 256 * 1024 * 1024) throw new InvalidDataException("P2CZ 大小无效");
        if (blocks != (size + 1048575) / 1048576) throw new InvalidDataException("P2CZ 分块数不匹配");
        var output = new byte[size];
        var p = 16;
        var done = 0;
        for (var b = 0; b < blocks; b++)
        {
            if (p + 9 > data.Length) throw new InvalidDataException("P2CZ 分块头被截断");
            var n = BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(p));
            var packed = BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(p + 4));
            var codec = data[p + 8];
            p += 9;
            var expect = Math.Min(1048576, size - done);
            if (n != expect || packed < 1 || packed > n || p + packed > data.Length)
                throw new InvalidDataException("P2CZ 分块参数无效");
            if (codec == 0)
            {
                Buffer.BlockCopy(data, p, output, done, n);
            }
            else if (codec == 2)
            {
                var block = Lz4Block(data, p, packed, n);
                Buffer.BlockCopy(block, 0, output, done, n);
            }
            else
            {
                throw new InvalidDataException("不支持的 P2CZ 压缩方式：" + codec);
            }
            p += packed;
            done += n;
        }
        if (done != size || p != data.Length) throw new InvalidDataException("P2CZ 数据长度不匹配");
        return output;
    }

    private static byte[] Lz4Block(byte[] src, int srcOff, int srcLen, int dstLen)
    {
        var dst = new byte[dstLen];
        var sp = srcOff;
        var send = srcOff + srcLen;
        var dp = 0;
        while (sp < send)
        {
            var token = src[sp++];
            var litLen = token >> 4;
            if (litLen == 15)
            {
                while (true)
                {
                    if (sp >= send) throw new InvalidDataException("LZ4 字面量长度被截断");
                    var x = src[sp++];
                    litLen += x;
                    if (x != 255) break;
                }
            }
            if (sp + litLen > send || dp + litLen > dstLen)
                throw new InvalidDataException("LZ4 字面量越界");
            Buffer.BlockCopy(src, sp, dst, dp, litLen);
            sp += litLen;
            dp += litLen;
            if (sp >= send) break;
            if (sp + 2 > send) throw new InvalidDataException("LZ4 匹配偏移被截断");
            var offset = src[sp] | (src[sp + 1] << 8);
            sp += 2;
            if (offset == 0 || offset > dp) throw new InvalidDataException("LZ4 匹配偏移无效");
            var matchLen = token & 0x0F;
            if (matchLen == 15)
            {
                while (true)
                {
                    if (sp >= send) throw new InvalidDataException("LZ4 匹配长度被截断");
                    var x = src[sp++];
                    matchLen += x;
                    if (x != 255) break;
                }
            }
            matchLen += 4;
            if (dp + matchLen > dstLen) throw new InvalidDataException("LZ4 匹配越界");
            var mp = dp - offset;
            for (var i = 0; i < matchLen; i++) dst[dp + i] = dst[mp + i];
            dp += matchLen;
        }
        if (dp != dstLen) throw new InvalidDataException("LZ4 解压长度不匹配");
        return dst;
    }

    private sealed class Br
    {
        private readonly byte[] _b;
        private int _p;
        public Br(byte[] b, int pos, int len)
        {
            _b = b;
            _p = pos;
            Len = len;
        }
        public int Pos => _p;
        public int Len { get; }
        private void Need(int n)
        {
            if (n < 0 || _p + n > Len) throw new InvalidDataException("动作数据被截断");
        }
        public byte U8()
        {
            Need(1);
            return _b[_p++];
        }
        public int I32()
        {
            Need(4);
            var v = BinaryPrimitives.ReadInt32LittleEndian(_b.AsSpan(_p, 4));
            _p += 4;
            return v;
        }
        public float F32()
        {
            Need(4);
            var v = BinaryPrimitives.ReadSingleLittleEndian(_b.AsSpan(_p, 4));
            _p += 4;
            return v;
        }
        public string Str()
        {
            var n = I32();
            if (n < 0 || n > 32768) throw new InvalidDataException("动作文本长度无效");
            Need(n);
            var s = Encoding.UTF8.GetString(_b, _p, n);
            _p += n;
            return s;
        }
    }
}
