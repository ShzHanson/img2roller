// installer/Installer.cs -- img2roller Windows setup wizard.
//
// Self-contained WinForms installer.  The final setup exe produced by
// installer/build.py is laid out as:
//
//     [installer PE][payload.zip bytes][16-byte footer]
//     footer = 8 bytes little-endian payload start offset (= PE length)
//            + 8 bytes ASCII magic "IMG2ROL1"
//
// The magic is located by scanning backwards from EOF within a bounded
// 1 MiB window, so a certificate table appended by Authenticode signing
// after the fact does not break payload lookup.
//
// Compiled with the .NET Framework 4 in-box csc.exe (C# 5 only): no string
// interpolation, no null-conditional operators, no expression-bodied
// members.  Chinese UI text is kept as plain UTF-8 literals; build.py feeds
// csc a UTF-8 with BOM copy plus /codepage:65001.
//
// What the installer does:
//   * extracts the payload zip into the chosen directory via a staging
//     directory, then swaps python/app into place (the user data "out"
//     directory is never touched);
//   * creates start menu / desktop shortcuts (WScript.Shell);
//   * writes an HKCU uninstall registry entry (no admin rights required).

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace Img2Roller.Setup
{
    // -------------------------------------------------------------------
    // Payload: locate the zip appended after this PE.
    // -------------------------------------------------------------------
    internal static class Payload
    {
        internal const string Magic = "IMG2ROL1";
        private static readonly byte[] MagicBytes = Encoding.ASCII.GetBytes(Magic);
        private const long ScanWindow = 1L << 20; // same bound as installer/build.py

        internal static string ExePath
        {
            get
            {
                Assembly asm = Assembly.GetEntryAssembly();
                if (asm != null && !string.IsNullOrEmpty(asm.Location)) return asm.Location;
                return Process.GetCurrentProcess().MainModule.FileName;
            }
        }

        /// <summary>Locate the appended payload; fills offset and end ([offset, end)).</summary>
        internal static void Locate(Stream stream, out long offset, out long end)
        {
            offset = 0;
            end = 0;
            long total = stream.Length;
            if (total < 16)
                throw new InvalidDataException("安装包损坏：文件太小，缺少负载尾部标记。");
            long searchStart = Math.Max(0, total - ScanWindow);
            byte[] window = new byte[total - searchStart];
            stream.Position = searchStart;
            ReadExactly(stream, window, window.Length);
            long rel = LastIndexOf(window, MagicBytes);
            if (rel < 0)
                throw new InvalidDataException("安装包损坏：未找到负载魔数 " + Magic + "（不是已拼装的安装包？）。");
            long magicPos = searchStart + rel;
            if (magicPos < 8)
                throw new InvalidDataException("安装包损坏：负载偏移缺失。");
            byte[] offBytes = new byte[8];
            stream.Position = magicPos - 8;
            ReadExactly(stream, offBytes, 8);
            offset = BitConverter.ToInt64(offBytes, 0);
            if (offset <= 0 || offset >= total)
                throw new InvalidDataException("安装包损坏：负载偏移非法（" + offset.ToString(CultureInfo.InvariantCulture) + "）。");
            end = magicPos - 8;
            if (offset >= end)
                throw new InvalidDataException("安装包损坏：负载区间非法。");
        }

        private static void ReadExactly(Stream stream, byte[] buffer, int count)
        {
            int got = 0;
            while (got < count)
            {
                int n = stream.Read(buffer, got, count - got);
                if (n <= 0) throw new IOException("安装包读取中断。");
                got += n;
            }
        }

        private static long LastIndexOf(byte[] haystack, byte[] needle)
        {
            if (needle.Length > haystack.Length) return -1;
            for (long i = haystack.Length - needle.Length; i >= 0; i--)
            {
                int j = 0;
                while (j < needle.Length && haystack[i + j] == needle[j]) j++;
                if (j == needle.Length) return i;
            }
            return -1;
        }
    }

    /// <summary>Read-only seekable view of [offset, offset+length) of another stream.</summary>
    internal sealed class OffsetStream : Stream
    {
        private readonly Stream _inner;
        private readonly long _offset;
        private readonly long _length;
        private long _position;

        internal OffsetStream(Stream inner, long offset, long length)
        {
            _inner = inner;
            _offset = offset;
            _length = length;
            _position = 0;
        }

        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return _length; } }

        public override long Position
        {
            get { return _position; }
            set
            {
                if (value < 0 || value > _length) throw new IOException("负载流位置越界。");
                _position = value;
            }
        }

        public override int Read(byte[] buffer, int offset, int count)
        {
            long left = _length - _position;
            if (left <= 0) return 0;
            if (count > left) count = (int)left;
            _inner.Position = _offset + _position;
            int n = _inner.Read(buffer, offset, count);
            if (n > 0) _position += n;
            return n;
        }

        public override long Seek(long offset, SeekOrigin origin)
        {
            long target;
            if (origin == SeekOrigin.Begin) target = offset;
            else if (origin == SeekOrigin.Current) target = _position + offset;
            else target = _length + offset;
            Position = target;
            return _position;
        }

        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }

        protected override void Dispose(bool disposing)
        {
            // The inner stream is owned by the caller; do not close it here.
            base.Dispose(disposing);
        }
    }

    // -------------------------------------------------------------------
    // Logger.
    // -------------------------------------------------------------------
    internal sealed class Logger : IDisposable
    {
        private readonly StreamWriter _file;

        internal string FilePath { get; private set; }

        internal Logger(string path)
        {
            StreamWriter file = null;
            if (string.IsNullOrEmpty(path))
            {
                path = System.IO.Path.Combine(
                    System.IO.Path.GetTempPath(),
                    "img2roller-setup-" + DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture) + ".log");
            }
            try
            {
                string full = System.IO.Path.GetFullPath(path);
                string dir = System.IO.Path.GetDirectoryName(full);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                file = new StreamWriter(full, false, new UTF8Encoding(false));
                file.AutoFlush = true;
                FilePath = full;
            }
            catch
            {
                file = null;
                FilePath = null;
            }
            _file = file;
        }

        internal void Write(string level, string message)
        {
            string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture)
                + " [" + level + "] " + message;
            try { Console.WriteLine(line); }
            catch { }
            if (_file != null) { try { _file.WriteLine(line); } catch { } }
        }

        internal void Info(string message) { Write("INFO", message); }
        internal void Warn(string message) { Write("WARN", message); }
        internal void Error(string message) { Write("ERROR", message); }

        public void Dispose()
        {
            if (_file != null) _file.Dispose();
        }
    }

    // -------------------------------------------------------------------
    // Install options + engine (shared by the wizard and silent mode).
    // -------------------------------------------------------------------
    internal sealed class InstallOptions
    {
        internal string Dir;
        internal bool StartMenuShortcut = true;
        internal bool DesktopShortcut;
        internal bool LaunchAfterInstall;
    }

    internal sealed class InstallEngine
    {
        private readonly Logger _log;
        private long _installBytes;

        internal InstallEngine(Logger log)
        {
            _log = log;
        }

        internal long InstallBytes { get { return _installBytes; } }

        internal void Run(InstallOptions opt, Action<int, string> progress)
        {
            string dir = opt.Dir;
            string problem = ValidateDir(dir);
            if (problem != null) throw new InvalidOperationException(problem);
            Directory.CreateDirectory(dir);
            dir = Path.GetFullPath(dir);
            opt.Dir = dir;
            CleanupAbandoned(dir);
            string staging = Path.Combine(dir, ".staging-" + Guid.NewGuid().ToString("N"));
            string oldDir = Path.Combine(dir, ".old-" + Guid.NewGuid().ToString("N"));
            _log.Info("安装目录: " + dir);
            Directory.CreateDirectory(staging);
            try
            {
                ExtractPayload(staging, progress);
                Report(progress, -1, "正在整理文件…");
                SwapIntoPlace(staging, oldDir, dir);
                Report(progress, -1, "正在创建快捷方式…");
                List<string> shortcuts = CreateShortcuts(opt, dir);
                WriteUninstallList(dir, shortcuts);
                WriteRegistry(dir);
                Report(progress, 100, "安装完成。");
            }
            catch
            {
                TryDelete(staging);
                throw;
            }
        }

        /// <summary>
        /// Remove leftovers of an interrupted install (.staging-*/.old-*
        /// directories at the root of the install directory, ~200 MB each).
        /// Best effort: a locked directory is logged and skipped.
        /// </summary>
        private void CleanupAbandoned(string dir)
        {
            foreach (string name in Directory.GetFileSystemEntries(dir))
            {
                string baseName = Path.GetFileName(name);
                if (!Directory.Exists(name)
                    || (!baseName.StartsWith(".staging-", StringComparison.Ordinal)
                        && !baseName.StartsWith(".old-", StringComparison.Ordinal)))
                {
                    continue;
                }
                try
                {
                    Directory.Delete(name, true);
                    _log.Info("已清理上次安装遗留的目录：" + baseName);
                }
                catch (Exception ex)
                {
                    _log.Warn("清理遗留目录失败（跳过）：" + baseName + "：" + ex.Message);
                }
            }
        }

        /// <summary>Returns null when the directory is acceptable, otherwise a Chinese reason.</summary>
        internal static string ValidateDir(string rawDir)
        {
            if (string.IsNullOrWhiteSpace(rawDir)) return "安装目录不能为空。";
            string dir = rawDir.Trim();
            if (dir.IndexOfAny(Path.GetInvalidPathChars()) >= 0) return "安装目录包含非法字符。";
            if (!Path.IsPathRooted(dir)) return "请填写完整绝对路径（例如 C:\\Users\\user\\AppData\\Local\\Programs\\img2roller）。";
            string full;
            try { full = Path.GetFullPath(dir); }
            catch (Exception) { return "安装目录路径无效。"; }
            if (Directory.Exists(full))
            {
               string[] entries = Directory.GetFileSystemEntries(full);
               string marker = Path.Combine(full, ".img2roller-runtime");
               if (entries.Length > 0 && !File.Exists(marker))
                {
                    // A folder that only holds things the installer itself
                    // owns (user data "out", leftovers of an interrupted
                    // install) is fine to install into; anything foreign is
                    // still refused.
                    foreach (string entry in entries)
                    {
                        string name = Path.GetFileName(entry);
                        bool ours = (string.Equals(name, "out", StringComparison.OrdinalIgnoreCase) || name.StartsWith(".staging-", StringComparison.Ordinal)
                            || name.StartsWith(".old-", StringComparison.Ordinal)) && Directory.Exists(entry);
                        if (!ours)
                            return "所选目录不是空的，也不是 img2roller 的安装目录（缺少 .img2roller-runtime 标记）。请改用空目录，或选择已安装 img2roller 的目录。";
                    }
                }
            }
            return null;
        }

        /// <summary>
        /// True when some python.exe/pythonw.exe is running from this
        /// install's own python\ directory.  Matching is by executable path
        /// prefix, so Python installs elsewhere on the machine are irrelevant.
        /// Per-process errors (inaccessible MainModule, exited meanwhile) skip
        /// that process; a failure of the check itself returns false so the
        /// install is never blocked by it.
        /// </summary>
        internal static bool RunningFromInstallDir(string installDir)
        {
            try
            {
                string prefix = Path.GetFullPath(Path.Combine(installDir, "python"))
                    + Path.DirectorySeparatorChar;
                foreach (Process proc in Process.GetProcesses())
                {
                    try
                    {
                        string name = proc.ProcessName;
                        if (!name.StartsWith("python", StringComparison.OrdinalIgnoreCase)) continue;
                        string exe;
                        try { exe = proc.MainModule.FileName; }
                        catch (Exception) { continue; } // access denied or exited
                        if (string.IsNullOrEmpty(exe)) continue;
                        if (exe.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return true;
                    }
                    catch (Exception) { continue; }
                }
            }
            catch (Exception)
            {
                // The check itself failed: do not block the install for that.
                return false;
            }
            return false;
        }

        private static void Report(Action<int, string> progress, int percent, string message)
        {
            if (progress != null) progress(percent, message);
        }

        private void ExtractPayload(string staging, Action<int, string> progress)
        {
            string self = Payload.ExePath;
            _log.Info("安装包: " + self);
            using (FileStream fs = new FileStream(self, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                long offset, end;
                Payload.Locate(fs, out offset, out end);
                _log.Info(string.Format(CultureInfo.InvariantCulture,
                    "负载区间: {0} - {1}（{2} 字节）", offset, end, end - offset));
                using (ZipArchive zip = new ZipArchive(new OffsetStream(fs, offset, end - offset), ZipArchiveMode.Read))
                {
                    long totalBytes = 0;
                    int count = zip.Entries.Count;
                    foreach (ZipArchiveEntry entry in zip.Entries) totalBytes += entry.Length;
                    _installBytes = totalBytes;
                    _log.Info(string.Format(CultureInfo.InvariantCulture,
                        "负载条目: {0} 个，解压后 {1} 字节", count, totalBytes));
                    long done = 0;
                    int lastPct = -1;
                    string stagingRoot = Path.GetFullPath(staging).TrimEnd(Path.DirectorySeparatorChar)
                        + Path.DirectorySeparatorChar;
                    foreach (ZipArchiveEntry entry in zip.Entries)
                    {
                        if (entry.FullName.EndsWith("/", StringComparison.Ordinal)) continue;
                        string rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        string dest = Path.GetFullPath(Path.Combine(staging, rel));
                        if (!dest.StartsWith(stagingRoot, StringComparison.OrdinalIgnoreCase))
                            throw new IOException("负载条目路径越界：" + entry.FullName);
                        string destDir = Path.GetDirectoryName(dest);
                        if (!string.IsNullOrEmpty(destDir)) Directory.CreateDirectory(destDir);
                        using (Stream src = entry.Open())
                        using (FileStream outFs = new FileStream(dest, FileMode.Create, FileAccess.Write))
                        {
                            byte[] buffer = new byte[1 << 20];
                            int n;
                            while ((n = src.Read(buffer, 0, buffer.Length)) > 0)
                            {
                                outFs.Write(buffer, 0, n);
                                done += n;
                            }
                        }
                        if (progress != null && totalBytes > 0)
                        {
                            int pct = (int)(done * 100 / totalBytes);
                            if (pct != lastPct)
                            {
                                lastPct = pct;
                                progress(pct, "正在释放文件…");
                            }
                        }
                    }
                }
            }
        }

        /// <summary>
        /// Swap the freshly extracted tree into place.  Old python/app trees are
        /// moved aside (then deleted); user data such as out\ is never touched.
        /// </summary>
        private void SwapIntoPlace(string staging, string oldDir, string dir)
        {
            bool movedOld = false;
            foreach (string name in Directory.GetFileSystemEntries(staging))
            {
                if (!Directory.Exists(name)) continue;
                string baseName = Path.GetFileName(name);
                string dest = Path.Combine(dir, baseName);
                if (!Directory.Exists(dest)) continue;
                if (!movedOld)
                {
                    Directory.CreateDirectory(oldDir);
                    movedOld = true;
                }
                string aside = Path.Combine(oldDir, baseName);
                try
                {
                    Directory.Move(dest, aside);
                }
               catch (Exception ex)
               {
                    // Moving python/ aside failed mid-way: whatever already
                    // moved (e.g. app/) must go back, or the install dir
                    // loses it and the previous install stops working.
                    if (movedOld) RollBack(oldDir, dir);
                    throw new IOException("无法移动旧目录 " + baseName
                        + "（有程序正在使用该目录中的文件，例如杀毒软件正在扫描或编辑器打开了其中的文件；请关闭占用程序后重试）："
                        + ex.Message, ex);
               }
                _log.Info("旧目录已移到 " + aside);
            }
            try
            {
                foreach (string name in Directory.GetFileSystemEntries(staging))
                {
                    string baseName = Path.GetFileName(name);
                    string dest = Path.Combine(dir, baseName);
                    if (Directory.Exists(name))
                    {
                        Directory.Move(name, dest);
                    }
                    else
                    {
                        if (File.Exists(dest)) File.Delete(dest);
                        try
                        {
                            File.Move(name, dest);
                        }
                        catch (Exception ex)
                        {
                            throw new IOException("无法写入文件 " + baseName + "（可能被其他程序占用）：" + ex.Message, ex);
                        }
                    }
                }
            }
            catch (Exception)
            {
                // The old tree is parked in oldDir and the new tree is only
                // half moved in: restore the old version so the install
                // directory never ends up with neither.
                RollBack(oldDir, dir);
                throw;
            }
            Directory.Delete(staging, true);
            _log.Info("新文件已就位。");
            if (movedOld)
            {
                try
                {
                    Directory.Delete(oldDir, true);
                    _log.Info("旧版本文件已删除。");
                }
                catch (Exception ex)
                {
                    _log.Warn("旧版本文件删除失败，已保留在 " + oldDir + "：" + ex.Message);
                }
            }
        }

        /// <summary>
        /// Best-effort rollback after a failed swap: move the parked old
        /// directories back when (and only when) the target spot is empty.
        /// </summary>
        private void RollBack(string oldDir, string dir)
        {
            if (!Directory.Exists(oldDir))
            {
                _log.Warn("无需回滚（旧目录尚未移走，安装目录未被改动）。");
                return;
            }
            _log.Warn("安装中途失败，正在把旧版本挪回原位…");
            foreach (string aside in Directory.GetFileSystemEntries(oldDir))
            {
                string baseName = Path.GetFileName(aside);
                string dest = Path.Combine(dir, baseName);
                if (Directory.Exists(dest))
                {
                    // 旧目录挪走后目标位置为空，此时占住这里的目录树只可能
                    // 是刚从 staging 挪到一半的新树，删掉才能把旧版还原回去。
                    try
                    {
                        Directory.Delete(dest, true);
                        _log.Warn("回滚：已删除挪到一半的新目录 " + baseName + "，以便还原旧版本。");
                    }
                    catch (Exception ex)
                    {
                        _log.Error("回滚失败：无法删除半截的新目录 " + baseName + "：" + ex.Message);
                        continue;
                    }
                }
                else if (File.Exists(dest))
                {
                    _log.Warn("回滚跳过（目标位置是一个文件，保持新文件不动）：" + baseName);
                    continue;
                }
                try
                {
                    Directory.Move(aside, dest);
                    _log.Info("已回滚：" + baseName);
                }
                catch (Exception ex)
                {
                    _log.Error("回滚失败：" + baseName + "：" + ex.Message);
                }
            }
            try { Directory.Delete(oldDir, true); } catch { }
        }

        private List<string> CreateShortcuts(InstallOptions opt, string dir)
        {
            List<string> created = new List<string>();
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null)
                throw new InvalidOperationException("无法创建 WScript.Shell COM 组件，不能创建快捷方式。");
            dynamic shell = Activator.CreateInstance(shellType);
            string icon = Path.Combine(dir, "img2roller.ico") + ",0";
            string guiExe = Path.Combine(dir, "python", "pythonw.exe");
            string guiArgs = "-X utf8 -m img2roller.gui";
            string dropCmd = Path.Combine(dir, "生成滚轮.cmd");
            string uninstallCmd = Path.Combine(dir, "卸载 img2roller.cmd");

            if (opt.StartMenuShortcut)
            {
                string menu = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.StartMenu),
                    "Programs", "img2roller");
                Directory.CreateDirectory(menu);
                created.Add(NewShortcut(shell, Path.Combine(menu, "img2roller 图形界面.lnk"), guiExe, guiArgs, dir, icon));
                created.Add(NewShortcut(shell, Path.Combine(menu, "img2roller 拖拽生成（把图片拖到这里）.lnk"), dropCmd, "", dir, icon));
                created.Add(NewShortcut(shell, Path.Combine(menu, "卸载 img2roller.lnk"), uninstallCmd, "", dir, null));
            }
            if (opt.DesktopShortcut)
            {
                string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                created.Add(NewShortcut(shell, Path.Combine(desktop, "img2roller 图形界面.lnk"), guiExe, guiArgs, dir, icon));
            }
            return created;
        }

        private static string NewShortcut(dynamic shell, string lnkPath, string target,
            string arguments, string workDir, string iconLocation)
        {
            dynamic lnk = shell.CreateShortcut(lnkPath);
            lnk.TargetPath = target;
            lnk.Arguments = arguments ?? "";
            lnk.WorkingDirectory = workDir;
            if (!string.IsNullOrEmpty(iconLocation)) lnk.IconLocation = iconLocation;
            lnk.Save();
            return lnkPath;
        }

        /// <summary>
        /// Installer-owned files the uninstall script must delete from the
        /// install root, besides the shortcuts.  Deliberately excludes
        /// uninstall-list.txt and the uninstall .cmd itself: a running batch
        /// file cannot delete itself, and the script removes the list last.
        /// </summary>
        private static readonly string[] UninstallRootFiles = new string[]
        {
            "图形界面.vbs",
            "生成滚轮.cmd",
            "img2roller.cmd",
            "img2roller.ico",
            "runtime-manifest.json",
            ".img2roller-runtime",
            "第三方组件与许可.txt",
        };

        private void WriteUninstallList(string dir, List<string> shortcuts)
        {
            List<string> entries = new List<string>(shortcuts);
            foreach (string name in UninstallRootFiles)
            {
                string full = Path.Combine(dir, name);
                if (File.Exists(full)) entries.Add(full);
            }
            string path = Path.Combine(dir, "uninstall-list.txt");
            File.WriteAllLines(path, entries, new UTF8Encoding(false));
            _log.Info("卸载清单: " + path + "（" + entries.Count.ToString(CultureInfo.InvariantCulture) + " 条）");
        }

        private void WriteRegistry(string dir)
        {
            string uninstallCmd = Path.Combine(dir, "卸载 img2roller.cmd");
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(
                @"Software\Microsoft\Windows\CurrentVersion\Uninstall\img2roller"))
            {
                key.SetValue("DisplayName", "img2roller");
                key.SetValue("DisplayVersion", Program.VersionText());
                key.SetValue("Publisher", "img2roller contributors");
                key.SetValue("InstallLocation", dir);
                key.SetValue("DisplayIcon", Path.Combine(dir, "img2roller.ico"));
                key.SetValue("UninstallString", "cmd.exe /c \"\"" + uninstallCmd + "\"\"");
                long kb = _installBytes / 1024;
                key.SetValue("EstimatedSize", (int)Math.Min(int.MaxValue, kb), RegistryValueKind.DWord);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd", CultureInfo.InvariantCulture));
            }
            _log.Info("已写入卸载注册表项：HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\img2roller");
        }

        private static void TryDelete(string dir)
        {
            try
            {
                if (Directory.Exists(dir)) Directory.Delete(dir, true);
            }
            catch
            {
                // Best effort only; the main failure has already been logged.
            }
        }

        internal static Process LaunchGui(string dir)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = Path.Combine(dir, "python", "pythonw.exe");
            psi.Arguments = "-X utf8 -m img2roller.gui";
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            return Process.Start(psi);
        }
    }

    // -------------------------------------------------------------------
    // The wizard form: one window, four panels.
    // -------------------------------------------------------------------
    internal sealed class SetupForm : Form
    {
        private readonly Logger _log;
        private readonly InstallOptions _options = new InstallOptions();
        private readonly Panel[] _pages;
        private readonly Button _btnBack;
        private readonly Button _btnNext;
        private readonly Button _btnInstall;
        private readonly Button _btnCancel;
        private readonly Button _btnFinish;
        private TextBox _dirBox;
        private Label _dirHint;
        private CheckBox _chkStartMenu;
        private CheckBox _chkDesktop;
        private CheckBox _chkLaunch;
        private ProgressBar _progress;
        private Label _status;
        private bool _installing;
        private bool _failed;

        internal SetupForm(Logger log, string initialDir)
        {
            _log = log;
            Text = "img2roller 安装向导";
            ClientSize = new Size(560, 440);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;

            // Bottom button row.
            Panel footer = new Panel();
            footer.Dock = DockStyle.Bottom;
            footer.Height = 44;
            _btnNext = NewButton("下一步", OnNext, 460);
            _btnBack = NewButton("上一步", OnBack, 268);
            _btnInstall = NewButton("安装", OnInstall, 364);
            _btnCancel = NewButton("取消", OnCancel, 460);
            _btnFinish = NewButton("完成", OnFinish, 460);
            footer.Controls.Add(_btnNext);
            footer.Controls.Add(_btnBack);
            footer.Controls.Add(_btnInstall);
            footer.Controls.Add(_btnCancel);
            footer.Controls.Add(_btnFinish);

            // Top banner.
            Panel banner = new Panel();
            banner.Dock = DockStyle.Top;
            banner.Height = 64;
            banner.BackColor = Color.White;
            Label title = new Label();
            title.Text = "img2roller 安装向导";
            title.Font = new Font(SystemFonts.DialogFont, FontStyle.Bold);
            title.AutoSize = true;
            title.Location = new Point(16, 10);
            Label subtitle = new Label();
            subtitle.Text = "版本 " + Program.VersionText() + "　·　把图片变成 3D 打印滚章滚筒";
            subtitle.ForeColor = Color.DimGray;
            subtitle.AutoSize = true;
            subtitle.Location = new Point(18, 34);
            banner.Controls.Add(title);
            banner.Controls.Add(subtitle);

            // Content area with one panel per page.
            Panel content = new Panel();
            content.Dock = DockStyle.Fill;
            _pages = new Panel[] { BuildWelcomePage(), BuildDirPage(), BuildProgressPage(), BuildDonePage() };
            foreach (Panel page in _pages)
            {
                page.Dock = DockStyle.Fill;
                page.Visible = false;
                content.Controls.Add(page);
            }

            // Docking is applied in reverse order of the Controls collection,
            // so add the Fill panel first, then the top and bottom strips.
            Controls.Add(content);
            Controls.Add(banner);
            Controls.Add(footer);

            _dirBox.Text = string.IsNullOrEmpty(initialDir)
                ? Program.DefaultInstallDir()
                : initialDir;
            SetPage(0);
        }

        private static Button NewButton(string text, EventHandler onClick, int x)
        {
            Button b = new Button();
            b.Text = text;
            b.Size = new Size(88, 28);
            b.Location = new Point(x, 8);
            b.Click += onClick;
            return b;
        }

        private Panel NewPage()
        {
            Panel page = new Panel();
            page.Padding = new Padding(0);
            return page;
        }

        private Panel BuildWelcomePage()
        {
            Panel page = NewPage();
            Label intro = new Label();
            intro.Text = "img2roller 把一张图片变成可以 3D 打印的滚章滚筒（STL）：\n装到滚轮手柄上滚一圈，就能把图案印在纸或包裹上。\n\n点击「下一步」选择安装位置。";
            intro.AutoSize = true;
            intro.MaximumSize = new Size(505, 0);
            intro.Location = new Point(20, 14);
            page.Controls.Add(intro);

            Panel warn = new Panel();
            warn.BackColor = Color.FromArgb(255, 249, 227);
            warn.BorderStyle = BorderStyle.FixedSingle;
            warn.Location = new Point(20, 128);
            warn.Size = new Size(520, 132);
            Label warnTitle = new Label();
            warnTitle.Text = "需要另装 Blender";
            warnTitle.Font = new Font(SystemFonts.DialogFont, FontStyle.Bold);
            warnTitle.AutoSize = true;
            warnTitle.Location = new Point(14, 10);
            Label warnBody = new Label();
            warnBody.Text = "本安装包已内置 Python 运行环境，但不包含 Blender。\n生成 STL 需要 Blender（https://www.blender.org/download/，免费）；只看预览不需要。\n装好后 img2roller 会自动找到它。";
            warnBody.AutoSize = true;
            warnBody.MaximumSize = new Size(480, 0);
            warnBody.Location = new Point(14, 36);
            LinkLabel blenderLink = new LinkLabel();
            blenderLink.Text = "Blender 官网（免费下载）";
            blenderLink.AutoSize = true;
            blenderLink.Location = new Point(14, 96);
            blenderLink.LinkArea = new LinkArea(0, blenderLink.Text.Length);
            blenderLink.LinkClicked += OnBlenderLink;
            warn.Controls.Add(warnTitle);
            warn.Controls.Add(warnBody);
            warn.Controls.Add(blenderLink);
            page.Controls.Add(warn);
            return page;
        }

        private Panel BuildDirPage()
        {
            Panel page = NewPage();
            Label dirLabel = new Label();
            dirLabel.Text = "安装位置：";
            dirLabel.AutoSize = true;
            dirLabel.Location = new Point(20, 18);
            _dirBox = new TextBox();
            _dirBox.Location = new Point(20, 40);
            _dirBox.Width = 440;
            _dirBox.TextChanged += OnDirChanged;
            Button browse = new Button();
            browse.Text = "浏览…";
            browse.Location = new Point(466, 39);
            browse.Size = new Size(74, 23);
            browse.Click += OnBrowse;
            _chkStartMenu = new CheckBox();
            _chkStartMenu.Text = "创建开始菜单快捷方式";
            _chkStartMenu.Checked = true;
            _chkStartMenu.AutoSize = true;
            _chkStartMenu.Location = new Point(20, 80);
            _chkDesktop = new CheckBox();
            _chkDesktop.Text = "在桌面创建快捷方式";
            _chkDesktop.Checked = false;
            _chkDesktop.AutoSize = true;
            _chkDesktop.Location = new Point(20, 106);
            _dirHint = new Label();
            _dirHint.ForeColor = Color.Firebrick;
            _dirHint.Location = new Point(20, 140);
            _dirHint.Size = new Size(520, 72);
            page.Controls.Add(dirLabel);
            page.Controls.Add(_dirBox);
            page.Controls.Add(browse);
            page.Controls.Add(_chkStartMenu);
            page.Controls.Add(_chkDesktop);
            page.Controls.Add(_dirHint);
            return page;
        }

        private Panel BuildProgressPage()
        {
            Panel page = NewPage();
            _status = new Label();
            _status.Text = "正在准备…";
            _status.Location = new Point(20, 148);
            _status.Size = new Size(520, 44);
            _progress = new ProgressBar();
            _progress.Location = new Point(20, 200);
            _progress.Size = new Size(520, 22);
            page.Controls.Add(_status);
            page.Controls.Add(_progress);
            return page;
        }

        private Panel BuildDonePage()
        {
            Panel page = NewPage();
            Label done = new Label();
            done.Text = "安装完成。";
            done.Font = new Font(SystemFonts.DialogFont, FontStyle.Bold);
            done.AutoSize = true;
            done.Location = new Point(20, 48);
            Label hint = new Label();
            hint.Text = "还没有安装 Blender？生成 STL 需要 Blender（免费），现在就可以去下载。";
            hint.AutoSize = true;
            hint.Location = new Point(20, 92);
            LinkLabel getBlender = new LinkLabel();
            getBlender.Text = "现在去 blender.org 下载";
            getBlender.AutoSize = true;
            getBlender.Location = new Point(20, 118);
            getBlender.LinkArea = new LinkArea(0, getBlender.Text.Length);
            getBlender.LinkClicked += OnBlenderLink;
            _chkLaunch = new CheckBox();
            _chkLaunch.Text = "立即打开图形界面";
            _chkLaunch.Checked = true;
            _chkLaunch.AutoSize = true;
            _chkLaunch.Location = new Point(20, 156);
            page.Controls.Add(done);
            page.Controls.Add(hint);
            page.Controls.Add(getBlender);
            page.Controls.Add(_chkLaunch);
            return page;
        }

        private void SetPage(int index)
        {
            for (int i = 0; i < _pages.Length; i++) _pages[i].Visible = i == index;
            _btnNext.Visible = index == 0;
            _btnBack.Visible = index == 1;
            _btnInstall.Visible = index == 1;
            _btnFinish.Visible = index == 3;
            _btnCancel.Visible = index <= 2;
            _btnCancel.Enabled = index != 2 || !_installing;
            if (index == 0) AcceptButton = _btnNext;
            else if (index == 1) AcceptButton = _btnInstall;
            else if (index == 3) AcceptButton = _btnFinish;
            else AcceptButton = null;
        }

        private void OnNext(object sender, EventArgs e)
        {
            SetPage(1);
        }

        private void OnBack(object sender, EventArgs e)
        {
            SetPage(0);
        }

        private void OnBrowse(object sender, EventArgs e)
        {
            using (FolderBrowserDialog dlg = new FolderBrowserDialog())
            {
                dlg.Description = "选择 img2roller 的安装目录（建议选择空目录）。";
                dlg.ShowNewFolderButton = true;
                string current = _dirBox.Text.Trim();
                if (current.Length > 0 && Directory.Exists(current)) dlg.SelectedPath = current;
                if (dlg.ShowDialog(this) == DialogResult.OK) _dirBox.Text = dlg.SelectedPath;
            }
        }

        private void OnDirChanged(object sender, EventArgs e)
        {
            string problem = InstallEngine.ValidateDir(_dirBox.Text);
            _dirHint.Text = problem ?? "可以使用该目录。";
            _dirHint.ForeColor = problem == null ? Color.ForestGreen : Color.Firebrick;
        }

        private void OnInstall(object sender, EventArgs e)
        {
            string problem = InstallEngine.ValidateDir(_dirBox.Text);
            if (problem != null)
            {
                MessageBox.Show(this, problem, "img2roller 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            _options.Dir = Path.GetFullPath(_dirBox.Text.Trim());
            if (InstallEngine.RunningFromInstallDir(_options.Dir))
            {
                MessageBox.Show(this, "img2roller 正在运行，请先关闭图形界面和生成任务后再安装。",
                    "img2roller 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return; // stay on this page; the window stays closable
            }
            _options.StartMenuShortcut = _chkStartMenu.Checked;
            _options.DesktopShortcut = _chkDesktop.Checked;
            _installing = true;
            _failed = false;
            _btnCancel.Enabled = false;
            _progress.Value = 0;
            _status.ForeColor = SystemColors.ControlText;
            _status.Text = "正在准备…";
            SetPage(2);
            ControlBox = false; // 禁止在安装过程中关窗
            _log.Info("开始安装到 " + _options.Dir);
            InstallEngine engine = new InstallEngine(_log);
            Thread worker = new Thread(delegate()
            {
                try
                {
                    engine.Run(_options, OnProgress);
                    SafeInvoke(delegate
                    {
                        _installing = false;
                        ControlBox = true;
                        _progress.Value = _progress.Maximum;
                        SetPage(3);
                    });
                }
                catch (Exception ex)
                {
                    _log.Error("安装失败：" + ex);
                    SafeInvoke(delegate { ShowInstallFailure(ex); });
                }
            });
            worker.IsBackground = true;
            worker.SetApartmentState(ApartmentState.STA); // WScript.Shell COM likes an STA thread
            worker.Start();
        }

        private void OnProgress(int percent, string message)
        {
            SafeInvoke(delegate
            {
                if (percent >= 0)
                {
                    _progress.Value = Math.Max(_progress.Minimum, Math.Min(_progress.Maximum, percent));
                    _status.Text = message + " " + percent.ToString(CultureInfo.InvariantCulture) + "%";
                }
                else
                {
                    _status.Text = message;
                }
            });
        }

        private void SafeInvoke(Action action)
        {
            try
            {
                if (IsDisposed || !IsHandleCreated) return;
                if (InvokeRequired) Invoke(action);
                else action();
            }
            catch (ObjectDisposedException) { }
            catch (InvalidOperationException) { }
        }

        private void ShowInstallFailure(Exception ex)
        {
            _installing = false;
            _failed = true;
            ControlBox = true;
            _status.ForeColor = Color.Firebrick;
            string logPath = _log.FilePath ?? "（未能创建日志文件）";
            _status.Text = "安装失败，请查看日志：" + logPath;
            _progress.Value = 0;
            _btnCancel.Text = "关闭";
            _btnCancel.Enabled = true;
            MessageBox.Show(this, "安装失败：" + ex.Message + "\r\n日志：" + logPath,
                "img2roller 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        private void OnFinish(object sender, EventArgs e)
        {
            if (_chkLaunch.Checked)
            {
                try
                {
                    using (Process p = InstallEngine.LaunchGui(_options.Dir))
                    {
                        _log.Info("图形界面已启动" + (p == null ? "（进程返回空）。" : "，PID=" + p.Id + "。"));
                    }
                }
                catch (Exception ex)
                {
                    _log.Warn("启动图形界面失败：" + ex.Message);
                    MessageBox.Show(this, "启动图形界面失败：" + ex.Message + "\r\n可以稍后从开始菜单启动。",
                        "img2roller 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
            }
            Close();
        }

        private void OnCancel(object sender, EventArgs e)
        {
            if (_installing) return;
            if (_failed)
            {
                Close();
                return;
            }
            if (MessageBox.Show(this, "确定要取消安装吗？", "img2roller 安装向导",
                MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
            _log.Info("用户取消安装。");
            Close();
        }

        private void OnBlenderLink(object sender, LinkLabelLinkClickedEventArgs e)
        {
            Program.OpenUrl("https://www.blender.org/download/", this);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (_installing)
            {
                e.Cancel = true;
                MessageBox.Show(this, "正在安装，请稍候…", "img2roller 安装向导",
                    MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            base.OnFormClosing(e);
        }
    }

    // -------------------------------------------------------------------
    // Entry point: UI wizard by default, --silent for unattended installs.
    // -------------------------------------------------------------------
    internal static class Program
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AttachConsole(uint dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern uint GetConsoleOutputCP();

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetConsoleOutputCP(uint wCodePageID);

        // The console output code page to restore on exit; 0 = nothing attached.
        private static uint _consoleCpToRestore;

        private const string UsageText =
            "img2roller 安装程序\r\n\r\n" +
            "用法：\r\n" +
            "  img2roller-Setup.exe　　　　　　　　　打开图形安装向导\r\n" +
            "  img2roller-Setup.exe --silent [<安装目录>] [--no-start-menu] [--desktop] [--no-launch] [--log <日志文件>]\r\n" +
            "　　静默安装（无界面）。目录省略时安装到 %LOCALAPPDATA%\\Programs\\img2roller。\r\n" +
            "　　退出码：0 成功，1 安装失败，2 参数错误。\r\n" +
            "  img2roller-Setup.exe --dir <目录>　　打开向导并预填安装目录\r\n" +
            "  img2roller-Setup.exe --help　　　　　显示本帮助\r\n\r\n" +
            "注意：本安装包内置 Python 运行环境，不包含 Blender；生成 STL 需要另行安装 Blender。";

        [STAThread]
        private static int Main(string[] args)
        {
            bool silent = false;
            bool help = false;
            bool startMenu = true;
            bool desktop = false;
            bool launch = false;
            string dir = null;
            string logPath = null;
            string wizardDir = null;
            string unknown = null;
            string extra = null;
            string parseError = null;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (string.Equals(a, "--help", StringComparison.OrdinalIgnoreCase)
                    || string.Equals(a, "-h", StringComparison.OrdinalIgnoreCase)) help = true;
                else if (string.Equals(a, "--silent", StringComparison.OrdinalIgnoreCase)) silent = true;
                else if (string.Equals(a, "--no-start-menu", StringComparison.OrdinalIgnoreCase)) startMenu = false;
                else if (string.Equals(a, "--desktop", StringComparison.OrdinalIgnoreCase)) desktop = true;
                else if (string.Equals(a, "--no-launch", StringComparison.OrdinalIgnoreCase)) launch = false;
                else if (string.Equals(a, "--dir", StringComparison.OrdinalIgnoreCase))
                {
                    if (i + 1 >= args.Length) parseError = "--dir 缺少目录参数。";
                    else wizardDir = args[++i];
                }
                else if (string.Equals(a, "--log", StringComparison.OrdinalIgnoreCase))
                {
                    if (i + 1 >= args.Length) parseError = "--log 缺少日志文件路径。";
                    else logPath = args[++i];
                }
                else if (a.StartsWith("--", StringComparison.Ordinal))
                {
                    if (unknown == null) unknown = a;
                }
                else if (silent && dir == null) dir = a;
                else if (extra == null) extra = a;
            }

            if (help)
            {
                AttachParentConsole();
                try
                {
                    MessageBox.Show(UsageText, "img2roller 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                finally
                {
                    RestoreConsoleCodePage();
                }
                return 0;
            }

            if (silent)
            {
                AttachParentConsole();
                try
                {
                using (Logger log = new Logger(logPath))
                {
                    log.Info("img2roller 安装程序（静默模式），版本 " + VersionText());
                    if (parseError != null) return ArgError(log, parseError);
                    if (unknown != null) return ArgError(log, "未知参数：" + unknown);
                    if (extra != null) return ArgError(log, "多余参数：" + extra);
                    if (string.IsNullOrEmpty(dir)) dir = DefaultInstallDir();
                    string problem = InstallEngine.ValidateDir(dir);
                    if (problem != null)
                    {
                        log.Error(problem);
                        return 1;
                    }
                    if (InstallEngine.RunningFromInstallDir(dir))
                    {
                        log.Error("img2roller 正在运行，请先关闭图形界面和生成任务后再安装。");
                        return 1;
                    }
                    try
                    {
                        InstallOptions options = new InstallOptions();
                        options.Dir = dir;
                        options.StartMenuShortcut = startMenu;
                        options.DesktopShortcut = desktop;
                        options.LaunchAfterInstall = launch;
                        InstallEngine engine = new InstallEngine(log);
                        engine.Run(options, delegate(int percent, string message)
                        {
                            if (percent >= 0)
                                log.Info(percent.ToString("000", CultureInfo.InvariantCulture) + "% " + message);
                            else
                                log.Info(message);
                        });
                        log.Info("安装成功：" + options.Dir);
                        if (launch)
                        {
                            try
                            {
                                using (Process p = InstallEngine.LaunchGui(options.Dir))
                                {
                                    log.Info("图形界面已启动。");
                                }
                            }
                            catch (Exception ex)
                            {
                                log.Warn("启动图形界面失败（安装本身已完成）：" + ex.Message);
                            }
                        }
                        return 0;
                    }
                    catch (Exception ex)
                    {
                        log.Error("安装失败：" + ex);
                        return 1;
                    }
                }
                }
                finally
                {
                    RestoreConsoleCodePage();
                }
            }

            if (parseError != null || unknown != null || extra != null)
            {
                string message = parseError ?? (unknown != null ? "未知参数：" + unknown : "多余参数：" + extra);
                MessageBox.Show(message + "\r\n\r\n" + UsageText, "img2roller 安装向导",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 2;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (Logger log = new Logger(logPath))
            {
                log.Info("img2roller 安装向导，版本 " + VersionText());
                Application.Run(new SetupForm(log, wizardDir));
            }
            return 0;
        }

        private static int ArgError(Logger log, string message)
        {
            log.Error(message);
            log.Error(UsageText.Replace("\r\n", " | "));
            return 2;
        }

        internal static string VersionText()
        {
            Version v = Assembly.GetExecutingAssembly().GetName().Version;
            return v == null ? "未知" : v.ToString(3);
        }

        internal static string DefaultInstallDir()
        {
            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs", "img2roller");
        }

        internal static void OpenUrl(string url, Form owner)
        {
            try
            {
                Process.Start(url);
            }
            catch (Exception ex)
            {
                MessageBox.Show(owner, "无法打开链接：" + ex.Message, "img2roller 安装向导",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private static void AttachParentConsole()
        {
            try
            {
                if (AttachConsole(0xFFFFFFFFu))
                {
                    // Remember the user's code page: it is restored on exit.
                    _consoleCpToRestore = GetConsoleOutputCP();
                    // The UTF-8 writers below emit UTF-8 bytes; switch the
                    // console to decode them as UTF-8 (code page 65001).
                    Console.OutputEncoding = new UTF8Encoding(false);
                    StreamWriter outWriter = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false));
                    outWriter.AutoFlush = true;
                    Console.SetOut(outWriter);
                    StreamWriter errWriter = new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false));
                    errWriter.AutoFlush = true;
                    Console.SetError(errWriter);
                }
            }
            catch
            {
                // No parent console (double click) or switch failed: stay safe.
                _consoleCpToRestore = 0;
            }
        }

        private static void RestoreConsoleCodePage()
        {
            if (_consoleCpToRestore != 0)
            {
                try { SetConsoleOutputCP(_consoleCpToRestore); } catch { }
                _consoleCpToRestore = 0;
            }
        }
    }
}
