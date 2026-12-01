using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Windows.Forms;

[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

namespace YanziDriverKit {
    internal interface IKit {
        bool NativeX64();
        IDisposable LockApp();
        void StartApp();
    }

    internal static class Entry {
        internal static void Run(IKit kit) {
            if (!kit.NativeX64()) throw new InvalidOperationException("此驱动包只支持 Windows x64（AMD64）。");
            using (kit.LockApp()) kit.StartApp();
        }

        [STAThread]
        static int Main() {
            try {
                Run(new WindowsKit(AppDomain.CurrentDomain.BaseDirectory));
                return 0;
            } catch (Exception err) {
                MessageBox.Show(err.Message, "启动助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }

    internal sealed class WindowsKit : IKit {
        const string AppName = "YanziHelper.exe";
        // build_launcher.ps1 supplies these values in a private, transient source file.
        internal static readonly Dictionary<string, string> DriverHashes =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                {"ddc.exe", BuildHashes.Installer},
                {"ddhid63340.sys", BuildHashes.Driver},
                {"ddhid63340.inf", BuildHashes.Definition},
                {"ddhid63340.cat", BuildHashes.Catalog}
            };
        readonly string folder;
        internal WindowsKit(string folder) { this.folder = Path.GetFullPath(folder); }
        public bool NativeX64() { return Devices.NativeX64(); }

        internal static FileStream Verify(string path, string expected) {
            FileStream file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            try {
                using (SHA256 hash = SHA256.Create()) {
                    string actual = BitConverter.ToString(hash.ComputeHash(file)).Replace("-", "");
                    if (!String.Equals(actual, expected, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("文件校验失败：" + Path.GetFileName(path) + "。请从同一个发行 ZIP 重新完整解压。");
                }
                return file;
            } catch { file.Dispose(); throw; }
        }

        public IDisposable LockApp() { return Verify(Path.Combine(folder, AppName), BuildHashes.App); }
        sealed class OpenFiles : List<FileStream>, IDisposable {
            public void Dispose() { foreach (FileStream file in this) file.Dispose(); }
        }
        internal static IDisposable VerifyDriverFolder(string path) {
            if (!Directory.Exists(path)) throw new DirectoryNotFoundException("缺少 driver 文件夹。请完整解压发行 ZIP 后再启动。");
            string[] entries = Directory.GetFileSystemEntries(path);
            if (entries.Length != DriverHashes.Count || entries.Any(p => !DriverHashes.ContainsKey(Path.GetFileName(p))
                || (File.GetAttributes(p) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0))
                throw new InvalidDataException("driver 文件夹的内容不符合本发行版，请重新完整解压。");
            OpenFiles files = new OpenFiles();
            try {
                foreach (var required in DriverHashes) files.Add(Verify(Path.Combine(path, required.Key), required.Value));
                return files;
            } catch { files.Dispose(); throw; }
        }
        internal static ProcessStartInfo Command(string folder, string file) {
            return new ProcessStartInfo { FileName = Path.Combine(folder, file), WorkingDirectory = folder,
                                          UseShellExecute = false, Arguments = "" };
        }
        public void StartApp() {
            using (Process proc = Process.Start(Command(folder, AppName))) { }
        }
    }

    internal static class Devices {
        [StructLayout(LayoutKind.Sequential)]
        struct SystemInfo {
            public ushort Architecture, Reserved; public uint PageSize;
            public IntPtr MinimumAddress, MaximumAddress, ProcessorMask;
            public uint Processors, ProcessorType, AllocationGranularity;
            public ushort ProcessorLevel, ProcessorRevision;
        }
        [DllImport("kernel32.dll")] static extern void GetNativeSystemInfo(out SystemInfo info);
        [DllImport("kernel32.dll", SetLastError=true, ExactSpelling=true)]
        static extern bool IsWow64Process2(IntPtr process, out ushort processMachine, out ushort nativeMachine);
        internal static bool NativeX64() {
            try {
                ushort processMachine, nativeMachine;
                if (!IsWow64Process2(new IntPtr(-1), out processMachine, out nativeMachine))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                return nativeMachine == 0x8664;
            } catch (EntryPointNotFoundException) {
                SystemInfo info; GetNativeSystemInfo(out info); return info.Architecture == 9;
            }
        }
    }
}
