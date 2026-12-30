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

### Announcements

Text to speech and any `media_player.play_media` action with `announce: true` play over the music, which then continues as before. Rooms announced to in one action hear it together. Each room uses its own volume unless you give one, in percent:

```yaml
action: media_player.play_media
target:
  entity_id: [media_player.kitchen, media_player.study]
data:
  announce: true
  media_content_type: music
  media_content_id: media-source://media_source/local/doorbell.mp3
  extra:
    volume: 35
```

If the AmpliPi has only one path for digital music and it is in use, other rooms on that path are silent for the moment of the announcement.

Without `announce`, the same action plays a file, a station or, by its name, one of the AmpliPi's own sources.

### Browsing and searching

The media browser of a room shows the AmpliPi's sources and Home Assistant's own media: local files, radio stations and so on. Search looks through all of them. Rooms that play the same station share it, so it takes up one path only.

### Voice assistants and AI agents

An agent that may control Home Assistant gets tools to tell what plays in each room, play a source, group rooms and take them apart, and make an announcement. "Play jazz here" uses the room of the voice assistant that heard it. An agent only sees and changes the rooms that you expose to it under **Settings > Voice assistants > Expose**. Rooms grouped with an exposed room follow what it plays.

### The AmpliPi itself

The AmpliPi's own device shows its temperatures (also of the air in the case, if you added an SHT4x or BMP390 sensor), power and fan problems, and whether a source cannot be used and why. It has a button for each preset saved on the AmpliPi and, if you set up an equalizer there, a switch for it. **Download diagnostics** gives a file for problem reports, without addresses or passwords.

### Play along with another player

If a player such as a Sonos Port is connected to an input, rooms can turn on when it starts and off when it stops. Rooms that already play something else are left alone. When it stops, every room in the list that still plays that input goes off, also one that you put on it by hand.

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbrianhealey%2Fha-amplipi%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Famplipi%2Fplay_along.yaml)

### A dashboard card

The standard media control card shows the artwork, buttons, volume, sources, media browser and group of a room:

```yaml
type: grid
columns: 2
square: false
cards:
  - type: media-control
    entity: media_player.kitchen
  - type: media-control
    entity: media_player.study
```

## Requirements

- Home Assistant 2026.12 or later.
- An AmpliPi running the Go software, [ampli-pi4](https://github.com/brianhealey/ampli-pi4), version 0.7 or later. The original AmpliPi software is not supported.
- No login set on the AmpliPi. The integration cannot sign in yet.

## Install

1. In HACS, add `https://github.com/brianhealey/ha-amplipi` as a custom repository of type Integration, and download it.
2. Restart Home Assistant.
3. Open **Settings > Devices & services**. The AmpliPi appears there by itself; select **Add**. If it does not, select **Add integration**, choose AmpliPi and enter its address.

## Good to know

- **Off** disconnects a room. When the last room leaves, the music stops.
- Turning a room on, or choosing a source, never changes its volume. It unmutes a room that was silent, but not one that was muted while playing.
- An analog input shows as "on", because the AmpliPi cannot tell whether music is coming in.
- The AmpliPi has four audio paths, so at most four different things can play at once.
- If you rename a zone on the AmpliPi, reload the integration to see the new name.

## Remove

Delete the AmpliPi under **Settings > Devices & services**, then remove the download in HACS.
