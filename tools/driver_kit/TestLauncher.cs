using System;
using System.Collections.Generic;
using System.IO;
using YanziDriverKit;

internal static class TestLauncher {
    static int passed;
    sealed class Held : IDisposable {
        readonly Action done;
        public Held(Action done) { this.done = done; }
        public void Dispose() { done(); }
    }
    sealed class Fake : IKit {
        public bool X64 = true, AppOK = true;
        public List<string> Trace = new List<string>();
        public bool NativeX64() { Trace.Add("arch"); return X64; }
        public IDisposable LockApp() {
            Trace.Add("app-hash");
            if (!AppOK) throw new InvalidDataException("app hash");
            return new Held(delegate { Trace.Add("app-close"); });
        }
        public void StartApp() { Trace.Add("start"); }
    }
    static void Check(bool condition, string name) {
        if (!condition) throw new Exception("FAIL " + name);
        Console.WriteLine("PASS " + name); ++passed;
    }
    static string Run(Fake fake) {
        try { Entry.Run(fake); return null; } catch (Exception e) { return e.Message; }
    }
    static void Main(string[] args) {
        if (args.Length != 0 && args.Length != 2) throw new Exception("optional args: release directory and vendor driver directory");
        Fake f = new Fake();
        Check(Run(f) == null && String.Join(",", f.Trace) == "arch,app-hash,start,app-close", "launcher opens only the verified helper");
        f = new Fake { X64 = false };
        Check(Run(f) != null && f.Trace.Count == 1, "unsupported architecture blocks everything");
        f = new Fake { AppOK = false };
        Check(Run(f) != null && !f.Trace.Contains("start"), "bad app hash blocks launch");
        if (args.Length == 2) {
            using (new WindowsKit(args[0]).LockApp()) Check(true, "release app hash verified read-only");
            using (WindowsKit.VerifyDriverFolder(args[1])) Check(true, "all four vendor files verified read-only");
            bool mismatch = false;
            try { using (WindowsKit.Verify(Path.Combine(args[1], "ddc.exe"), "00")) { } } catch (InvalidDataException) { mismatch = true; }
            Check(mismatch, "actual file mismatch rejected");
        }
        string appFolder = args.Length == 2 ? args[0] : AppDomain.CurrentDomain.BaseDirectory;
        var command = WindowsKit.Command(appFolder, "YanziHelper.exe");
        Check(command.FileName == Path.Combine(appFolder, "YanziHelper.exe") && command.WorkingDirectory == appFolder
            && command.Arguments == "" && !command.UseShellExecute, "exact helper, cwd and no optional arguments");
        Console.WriteLine("Passed " + passed + " checks; no real installer or helper was started.");
    }
}
