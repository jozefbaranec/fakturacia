// Scanners through the Image Capture framework of macOS: both USB and network ones, without their own software.
// osascript -l JavaScript scan_mac.js list
// osascript -l JavaScript scan_mac.js scan <id> <folder>
// Prints one line of JSON.
ObjC.import("Foundation");
ObjC.import("ImageCaptureCore");

const SCANNERS = 0x2 | 0x100 | 0x200 | 0x400 | 0x800; // everywhere: USB, shared, Bonjour, Bluetooth
const FLATBED = 0;
const FEEDER = 3;
const devices = [];
const state = { complete: false, opened: false, ready: false, selected: false, finished: false, error: "", files: [] };

const failed = (error) => {
  if (!error || error.isNil()) return false;
  state.error = ObjC.unwrap(error.localizedDescription) || "chyba";
  return true;
};
const method = (types, implementation) => ({ types: ["void", types], implementation });
ObjC.registerSubclass({
  name: "FakturaciaScanner",
  superclass: "NSObject",
  methods: {
    "deviceBrowser:didAddDevice:moreComing:": method(["id", "id", "bool"], (_, device, more) => {
      devices.push(device);
      state.complete = !more;
    }),
    "deviceBrowser:didRemoveDevice:moreGoing:": method(["id", "id", "bool"], () => {}),
    "device:didOpenSessionWithError:": method(["id", "id"], (_, error) => { if (!failed(error)) state.opened = true; }),
    "deviceDidBecomeReady:": method(["id"], () => { state.ready = true; }),
    "device:didCloseSessionWithError:": method(["id", "id"], () => {}),
    "didRemoveDevice:": method(["id"], () => { state.error = "Skener sa odpojil."; }),
    "scannerDevice:didSelectFunctionalUnit:error:": method(["id", "id", "id"], (_, unit, error) => { if (!failed(error)) state.selected = true; }),
    "scannerDevice:didScanToURL:": method(["id", "id"], (_, url) => { state.files.push(ObjC.unwrap(url.path)); }),
    "scannerDevice:didCompleteScanWithError:": method(["id", "id"], (_, error) => { failed(error); state.finished = true; }),
  },
});

function wait(seconds, done) {
  const end = Date.now() + seconds * 1000;
  while (!done() && !state.error && Date.now() < end) {
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
  }
  return done();
}

function select(scanner, type) {
  if (Number(scanner.selectedFunctionalUnit.type) === type) return true;
  state.selected = false;
  scanner.requestSelectFunctionalUnit(type);
  return wait(20, () => state.selected);
}

function scan(scanner, delegate, folder) {
  scanner.delegate = delegate;
  scanner.requestOpenSession;
  if (!wait(30, () => state.opened && state.ready)) return state.error || "Skener neodpovedá. Skontroluj, či je zapnutý.";
  const types = ObjC.deepUnwrap(scanner.availableFunctionalUnitTypes).map(Number);
  let type = types.includes(FLATBED) ? FLATBED : types[0];
  if (types.includes(FEEDER) && select(scanner, FEEDER) && scanner.selectedFunctionalUnit.documentLoaded) type = FEEDER;
  if (!select(scanner, type)) return state.error || "Skener sa nepodarilo nastaviť.";

  const unit = scanner.selectedFunctionalUnit;
  const at300 = Number(unit.supportedResolutions.indexGreaterThanOrEqualToIndex(300));
  unit.resolution = at300 > 0 && at300 <= 1200 ? at300 : Number(unit.supportedResolutions.lastIndex);
  unit.pixelDataType = 2; // colour
  unit.bitDepth = 8;
  unit.measurementUnit = 0; // inches
  const size = unit.physicalSize;
  unit.scanArea = $.NSMakeRect(0, 0, Math.min(size.width, 8.5), Math.min(size.height, 11.7));
  scanner.transferMode = 0; // files
  scanner.downloadsDirectory = $.NSURL.fileURLWithPathIsDirectory(folder, true);
  scanner.documentName = "sken";
  scanner.documentUTI = "public.jpeg";
  scanner.requestScan;
  if (!wait(240, () => state.finished)) {
    if (!state.error) scanner.cancelScan;
    return state.error || "Skenovanie trvá príliš dlho.";
  }
  return state.error;
}

function run([command, id, folder]) {
  const browser = $.ICDeviceBrowser.alloc.init;
  const delegate = $.FakturaciaScanner.alloc.init;
  browser.delegate = delegate;
  browser.browsedDeviceTypeMask = SCANNERS;
  browser.start;
  const wanted = () => devices.find((d) => ObjC.unwrap(d.UUIDString) === id);
  if (command === "list") {
    wait(5, () => false); // network scanners answer one after another
    browser.stop;
    return JSON.stringify(devices.map((d) => ({ id: ObjC.unwrap(d.UUIDString), name: ObjC.unwrap(d.name) })));
  }
  if (!wait(15, wanted)) return JSON.stringify({ error: "Skener sa nenašiel. Skontroluj, či je zapnutý a pripojený.", files: [] });
  const scanner = wanted();
  const error = scan(scanner, delegate, folder);
  if (state.opened) {
    scanner.requestCloseSession;
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.5));
  }
  browser.stop;
  return JSON.stringify({ error, files: state.files });
}
