import Lake
open Lake DSL

package «certified_timing» where
  leanOptions := #[⟨`autoImplicit, false⟩]

target platformO pkg : System.FilePath := do
  let oFile := pkg.buildDir / "c" / "platform.o"
  let srcJob ← inputTextFile <| pkg.dir / "c" / "platform.c"
  let weakArgs := #["-I", (← getLeanIncludeDir).toString]
  buildO oFile srcJob weakArgs #["-fPIC", "-O2", "-Wall"] "cc" getLeanTrace

extern_lib libleanplatform pkg := do
  let ffiO ← platformO.fetch
  let name := nameToStaticLib "leanplatform"
  buildStaticLib (pkg.staticLibDir / name) #[ffiO]

@[default_target]
lean_lib «CertifiedTiming» where
  globs := #[.one `CertifiedTiming, .submodules `CertifiedTiming]

@[default_target]
lean_exe «timing-verifier» where
  root := `Main
