using Mono.Cecil;
using Mono.Cecil.Cil;
using System.Security.Cryptography;
using System.Text.Json;
if(args.Length != 3) throw new ArgumentException("original bridge output");
string Sha(string path)=>Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path))).ToLowerInvariant();
const string expected="3b74451386d8bb90d1cba9bf423eff9e2fe9ba1d7b3ed4ce6e3341b2b932b93a";
if(Sha(args[0])!=expected)throw new Exception("Source must be the accepted Mac Rewired baseline");
if(File.Exists(args[2]))throw new IOException("Refusing to overwrite candidate");
var resolver=new DefaultAssemblyResolver();
resolver.AddSearchDirectory(Path.GetDirectoryName(Path.GetFullPath(args[0]))!);
using var original=AssemblyDefinition.ReadAssembly(args[0],new ReaderParameters{AssemblyResolver=resolver,InMemory=true});
using var bridge=AssemblyDefinition.ReadAssembly(args[1],new ReaderParameters{InMemory=true});
var module=original.MainModule;
var type=module.GetType("Rewired.UnityInputHelper");
var modified=new List<object>();
var nativePads=bridge.MainModule.GetType("RoR2Arm64.Input.MacGamepadInput");
var axis=module.ImportReference(bridge.MainModule.GetType("RoR2Arm64.Input.MacDpadInput").Methods.Single(x=>x.Name=="TryReadAxis"));
var button=module.ImportReference(nativePads.Methods.Single(x=>x.Name=="TryReadButton"));
PatchRead("GetJoystickAxisValueByJoystickId", module.TypeSystem.Single, axis);
PatchRead("GetJoystickAxisRawValueByJoystickId", module.TypeSystem.Single, axis);
PatchRead("GetJoystickButtonValueByJoystickId", module.TypeSystem.Boolean, button);

// Only the Unity joystick driver's initial enumeration and hot-plug refresh
// should see the added slots. The other callers are input diagnostics.
var names=module.ImportReference(nativePads.Methods.Single(x=>x.Name=="GetJoystickNames"));
foreach (uint rid in new uint[]{0x08f5, 0x08ff}) {
 var method=(MethodDefinition)module.LookupToken(new MetadataToken(TokenType.Method, rid));
 var call=method.Body.Instructions.Single(instruction=>instruction.OpCode==OpCodes.Call &&
    instruction.Operand is MethodReference reference && reference.FullName=="System.String[] UnityEngine.Input::GetJoystickNames()");
 call.Operand=names;
 modified.Add(new{name=method.FullName,token=method.MetadataToken.ToString(),replacement=names.FullName});
}
original.Write(args[2]);
Console.WriteLine(JsonSerializer.Serialize(new{source=args[0],sourceSha256=expected,bridgeSha256=Sha(args[1]),output=args[2],sha256=Sha(args[2]),modified},new JsonSerializerOptions{WriteIndented=true}));

void PatchRead(string name, TypeReference resultType, MethodReference hook) {
 var method=type.Methods.Single(x=>x.Name==name);
 if(!method.IsStatic||method.ReturnType.FullName!=resultType.FullName||method.Parameters.Count!=2||method.Parameters.Any(x=>x.ParameterType.FullName!="System.Int32")||method.Body.HasExceptionHandlers)throw new Exception("Unexpected boundary signature");
 var originalInstructions=method.Body.Instructions.Select(x=>x.ToString()).ToArray();
 var value=new VariableDefinition(resultType);method.Body.Variables.Add(value);method.Body.InitLocals=true;
 var il=method.Body.GetILProcessor();var first=method.Body.Instructions[0];
 foreach(var inst in new[]{il.Create(OpCodes.Ldarg_0),il.Create(OpCodes.Ldarg_1),il.Create(OpCodes.Ldloca,value),il.Create(OpCodes.Call,hook),il.Create(OpCodes.Brfalse,first),il.Create(OpCodes.Ldloc,value),il.Create(OpCodes.Ret)})il.InsertBefore(first,inst);
 modified.Add(new{name,token=method.MetadataToken.ToString(),originalInstructions,prefix=hook.FullName});
}
