# Voices for the hearing tests

`voices.npz`: a few seconds of real speech at 16 kHz (8-bit mu-law), used by `tests/audio/test_hearing.py`.

| Array | What | From |
| --- | --- | --- |
| `reader` | 9 s of one person reading: stands in for LittleBot's voice | LibriSpeech `dev-clean`, reader 1673 |
| `person` | 3.2 s of another person reading: somebody in the room | LibriSpeech `dev-clean`, reader 777 |
| `stop` | the word "stop" | Speech Commands v2, `stop/8fe67225` |

Both data sets are published under CC BY 4.0: LibriSpeech by V. Panayotov, G. Chen, D. Povey and S. Khudanpur
(2015, from LibriVox recordings), Speech Commands by P. Warden / Google (2018). Levels were evened out and the
ends faded. No recording of the people LittleBot lives with is in this repository.
