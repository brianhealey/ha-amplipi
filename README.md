# AmpliPi for Home Assistant

Every room of an AmpliPi becomes a speaker in Home Assistant. Changes show up at once, whichever app made them.

You choose what a room plays, such as AirPlay, Spotify, a radio station or an analog input. The integration finds a free audio path by itself. If all of them are in use, it tells you by which rooms.

Each room shows the song, artist, album and artwork, and has the buttons its source supports:

| Source | Song and artwork | Buttons |
|---|---|---|
| AirPlay | Yes | Play, pause, stop, next, previous |
| Spotify | Yes | Play, pause, next, previous, seek, shuffle, repeat |
| Pandora | Yes | Play, pause, next |
| Lyrion / Logitech Media Server | Yes | Play, pause, stop, next, previous, seek, shuffle, repeat |
| DLNA | Yes | Play, pause, stop, seek |
| Files | Yes | Play, pause, stop, next, previous, seek |
| Bluetooth | Song only | Play, pause, stop, next, previous |
| Internet radio | Song, if the station sends it | Play, stop |
| FM radio | No | None |
| Analog inputs | From the linked player | From the linked player |

Rooms can be grouped like Sonos speakers: joining a room makes it hear what the first one hears, at its own volume. A room that leaves the group is turned off.

A room with more than one pair of speakers can use several zones. **Add combined room** on the AmpliPi's page in **Settings > Devices & services** makes them one player, with one volume that keeps the balance between the zones. Edit or delete it there at any time; deleting it brings the separate players back.

If a player that Home Assistant knows is connected to an analog input, such as a Sonos Port, choose it under **Settings > Devices & services > AmpliPi > Configure**. Rooms that listen to that input then show its song and pass on its buttons.

## Requirements

- Home Assistant 2026.12 or later.
- An AmpliPi running the Go software, [ampli-pi4](https://github.com/brianhealey/ampli-pi4), new enough to report a unit ID. The original AmpliPi software is not supported.

## Install

1. In HACS, add `https://github.com/brianhealey/ha-amplipi` as a custom repository of type Integration, and download it.
2. Restart Home Assistant.
3. Open **Settings > Devices & services**. The AmpliPi appears there by itself; select **Add**. If it does not, select **Add integration**, choose AmpliPi and enter its address.

## Good to know

- **Off** disconnects a room. When the last room leaves, the music stops.
- Turning a room on, or choosing a source, never changes its volume. It unmutes a room that was silent, but not one that was muted while playing.
- An analog input shows as "on", because the AmpliPi cannot tell whether music is coming in.
- The AmpliPi has four audio paths, so at most four different things can play at once.

## Remove

Delete the AmpliPi under **Settings > Devices & services**, then remove the download in HACS.
