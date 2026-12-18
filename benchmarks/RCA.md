# Root-cause ranking

Produced by `python benchmarks/rca.py --seeds 20`. PR@k is the share of faults whose true cause is among the
first k tags ranked (PyRCA's measure); `avg@3` is the mean of top-1, top-2 and top-3.

Both sources are the library's own simulators, so this is a smoke test, not evidence for defaults. A public
root-cause benchmark is still needed.

### Synthetic process networks (20 seeds, 8 faults each)

|             |   top1 |   top3 |   avg@3 |   n |
|:------------|-------:|-------:|--------:|----:|
| first_mover |  0.119 |  0.35  |   0.242 | 160 |
| largest     |  0.175 |  0.356 |   0.29  | 160 |
| cause       |  0.788 |  0.906 |   0.856 | 160 |
| cause_true  |  0.838 |  0.925 |   0.888 | 160 | 

Top-1 by fault type:

| type   |   first_mover |   largest |   cause |   cause_true |
|:-------|--------------:|----------:|--------:|-------------:|
| drift  |          0.08 |      0.16 |    0.84 |         0.95 |
| gain   |          0.09 |      0.18 |    0.78 |         0.84 |
| noise  |          0.17 |      0.15 |    0.66 |         0.61 |
| shift  |          0.14 |      0.22 |    0.89 |         0.97 | 

### Scenario faults with a measured cause (13)

|             |   top1 |   top3 |   avg@3 |   n |
|:------------|-------:|-------:|--------:|----:|
| first_mover |  0     |  0     |   0     |  13 |
| largest     |  0.615 |  0.769 |   0.692 |  13 |
| cause       |  0.462 |  0.615 |   0.513 |  13 | 

Rank of the true cause (1 = first):

| scenario               | fault             | true_cause        |   first_mover |   largest |   cause |
|:-----------------------|:------------------|:------------------|--------------:|----------:|--------:|
| three_stage_compressor | s2_valve_leak     | s2_dvc_t          |            31 |         5 |       4 |
| three_stage_compressor | cooler2_fan_trip  | cooler2_fan_vib   |            15 |         1 |       3 |
| gas_lift_field         | compression_upset | GLC.unit_B_speed  |            14 |         1 |       1 |
| pump_train             | cavitation_1      | tank_level        |            13 |         1 |      12 |
| pump_train             | cavitation_2      | tank_level        |            17 |         4 |      11 |
| pump_train             | cavitation_3      | tank_level        |             6 |         1 |       6 |
| multi_facility         | C_water_inj_trip  | C.water_inj_pump  |             4 |         1 |       1 |
| pipeline_linepack      | station_trip      | STN.units_running |             5 |         2 |       1 |
| compressor_station     | u1_trip           | U1.running        |            16 |         1 |       1 |
| gathering_network      | plant_trip        | PLANT.running     |            19 |         1 |       1 |
| instrument_air         | c2_trip           | C2.running        |             5 |         1 |      11 |
| compressor_fleet       | s_thermal_valve   | S.oil_t           |            12 |         4 |       1 |
| compressor_fleet       | c_toward_surge    | C.suction_p       |             9 |         3 |       3 | 

_12 s_
