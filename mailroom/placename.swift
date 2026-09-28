// A place name for a latitude and longitude, from macOS's own geocoder.
//
//     placename 52.3622 4.8832   →   Max Euweplein 29, Amsterdam, Netherlands
//
// Used by mailroom/intake.py to say where an intake form was filled in.
// Compiled on first use into data/bin/placename (intake._placename_binary);
// the source is here so the binary can always be rebuilt from it.
//
// It asks Apple, the same geocoder Maps uses, and reads nothing on this Mac:
// no location permission is needed to name a point you already have. Prints
// one line on success, nothing on failure, and gives up after eight seconds.

import CoreLocation
import Foundation

let args = CommandLine.arguments
guard args.count == 3, let lat = Double(args[1]), let lon = Double(args[2]) else {
  exit(2)
}

var done = false
CLGeocoder().reverseGeocodeLocation(CLLocation(latitude: lat, longitude: lon)) { marks, _ in
  if let p = marks?.first {
    var parts: [String] = []
    for part in [p.name, p.locality, p.country] {
      if let s = part, !s.isEmpty, !parts.contains(s) { parts.append(s) }
    }
    if !parts.isEmpty { print(parts.joined(separator: ", ")) }
  }
  done = true
}
let end = Date().addingTimeInterval(8)
while !done && Date() < end {
  RunLoop.main.run(until: Date().addingTimeInterval(0.1))
}
