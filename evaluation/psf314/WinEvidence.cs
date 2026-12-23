// Read Windows' validated Authenticode state. Never select a timestamp from unverified input.
using System;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
[assembly:DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
public static class WinEvidence {
 [StructLayout(LayoutKind.Sequential)] struct FileInfo { public uint size; public IntPtr name,handle,subject; }
 [StructLayout(LayoutKind.Sequential)] struct Data {
  public uint size; public IntPtr callback,sip; public uint ui,revocation,choice; public IntPtr file;
  public uint action; public IntPtr state,url; public uint flags,context; public IntPtr settings;
 }
 [StructLayout(LayoutKind.Sequential)] struct Signer {
  public uint size,timeLow,timeHigh,chainCount; public IntPtr chain; public uint type;
  public IntPtr info; public uint error,counters; public IntPtr counterChain,chainContext;
 }
 [StructLayout(LayoutKind.Sequential)] struct CertHead {public uint size; public IntPtr cert;}
 [DllImport("wintrust.dll",ExactSpelling=true)] static extern int WinVerifyTrust(IntPtr window,ref Guid subject,ref Data data);
 [DllImport("wintrust.dll",ExactSpelling=true)] static extern IntPtr WTHelperProvDataFromStateData(IntPtr state);
 [DllImport("wintrust.dll",ExactSpelling=true)] static extern IntPtr WTHelperGetProvSignerFromChain(IntPtr data,uint signer,bool counter,uint counterIndex);
 static string Raw(Signer a) {
  if(a.chainCount<2||a.error!=0||a.chain==IntPtr.Zero||a.chainContext==IntPtr.Zero) throw new Exception("provider chain absent");
  var h=Marshal.PtrToStructure<CertHead>(a.chain);if(h.cert==IntPtr.Zero)throw new Exception("provider leaf absent");
  using(var x=new X509Certificate2(h.cert)){return Convert.ToHexString(x.RawData);}
 }
 public static string[] Inspect(string path) {
  var op=new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");var name=Marshal.StringToHGlobalUni(path);
  var fi=new FileInfo{size=(uint)Marshal.SizeOf<FileInfo>(),name=name};var p=Marshal.AllocHGlobal((int)fi.size);
  var d=new Data{size=(uint)Marshal.SizeOf<Data>(),ui=2,revocation=1,choice=1,file=p,action=1,flags=0x80};
  try{
   Marshal.StructureToPtr(fi,p,false);
   if(WinVerifyTrust(new IntPtr(-1),ref op,ref d)!=0 || d.state==IntPtr.Zero)throw new Exception("Authenticode/revocation refused");
   var s=WTHelperProvDataFromStateData(d.state);if(s==IntPtr.Zero)throw new Exception("provider absent");
   var m=WTHelperGetProvSignerFromChain(s,0,false,0);var t=WTHelperGetProvSignerFromChain(s,0,true,0);
   if(m==IntPtr.Zero || t==IntPtr.Zero)throw new Exception("linked timestamp absent");
   var main=Marshal.PtrToStructure<Signer>(m);var tsa=Marshal.PtrToStructure<Signer>(t);
   if(main.counters!=1||tsa.type!=0x10)throw new Exception("ambiguous timestamp");
   long asof=((long)main.timeHigh<<32)|main.timeLow;
   return new[]{Raw(main),Raw(tsa),DateTime.FromFileTimeUtc(asof).ToString("O")};
  } finally { if(d.state!=IntPtr.Zero){d.action=2;WinVerifyTrust(new IntPtr(-1),ref op,ref d);}
     Marshal.FreeHGlobal(p);Marshal.FreeHGlobal(name); }
 }
}
