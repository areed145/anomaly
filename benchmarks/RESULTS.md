# Benchmark summary

Mean over cases, sorted by VUS-PR (TSB-AD's recommended measure; range-based, so it credits alarms just before or after an event and is not inflated like point-adjusted F1). Event recall, event precision and false alerts per day use a threshold calibrated on each case's train part to the default alert budget (1 per week). `random` is uniform noise: the floor a dataset gives for free. Public benchmarks set defaults; `synthetic` is a smoke test only.

## tep (21 cases)

| detector              |   vus_pr |   auc_pr |   auc_roc |   event_recall |   event_precision |   false_alerts_per_day |   seconds |   tep_detection_rate |   tep_false_alarm_rate |
|:----------------------|---------:|---------:|----------:|---------------:|------------------:|-----------------------:|----------:|---------------------:|-----------------------:|
| sub_pca_max           |    0.988 |    0.961 |     0.893 |          0.571 |             0.57  |                  0.143 |     0.955 |                0.059 |                  0     |
| mahalanobis           |    0.981 |    0.973 |     0.913 |          0.952 |             0.94  |                  0.286 |     0.602 |                0.765 |                  0.001 |
| multi_ensemble        |    0.98  |    0.972 |     0.906 |          1     |             0.608 |                  8.857 |     0.876 |                0.777 |                  0.034 |
| pca_t2_spe            |    0.977 |    0.967 |     0.883 |          1     |             0.617 |                 12.714 |     0.065 |                0.69  |                  0.036 |
| pca_spe               |    0.975 |    0.965 |     0.874 |          1     |             0.661 |                 14.429 |     0.063 |                0.683 |                  0.041 |
| isolation_forest_lag2 |    0.967 |    0.953 |     0.834 |          1     |             0.907 |                  5.571 |     0.298 |                0.526 |                  0.055 |
| isolation_forest      |    0.964 |    0.948 |     0.82  |          1     |             0.952 |                  2.857 |     0.281 |                0.402 |                  0.011 |
| correlation_break     |    0.959 |    0.942 |     0.765 |          0.905 |             0.893 |                  0.429 |     0.402 |                0.357 |                  0.003 |
| robust_z_max          |    0.901 |    0.86  |     0.578 |          0.714 |             0.684 |                  1.143 |     0.221 |                0.076 |                  0.018 |
| streaming_mahalanobis |    0.881 |    0.833 |     0.541 |          0.524 |             0.524 |                  0.143 |     0.29  |                0.077 |                  0.009 |
| random                |    0.856 |    0.819 |     0.482 |          0     |             0     |                  0     |     0     |                0     |                  0     |

## skab (34 cases)

| detector              |   vus_pr |   auc_pr |   auc_roc |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:----------------------|---------:|---------:|----------:|---------------:|------------------:|-----------------------:|----------:|
| mahalanobis           |    0.864 |    0.841 |     0.825 |          0.912 |             0.603 |               2503.99  |     0.048 |
| pca_t2_spe            |    0.836 |    0.814 |     0.801 |          0.794 |             0.495 |               1581.17  |     0.009 |
| isolation_forest_lag2 |    0.799 |    0.77  |     0.769 |          0.824 |             0.53  |               2024.38  |     0.268 |
| isolation_forest      |    0.762 |    0.726 |     0.734 |          0.735 |             0.539 |               1013.7   |     0.254 |
| streaming_mahalanobis |    0.72  |    0.673 |     0.624 |          0.5   |             0.487 |                 24.816 |     0.215 |
| pca_spe               |    0.713 |    0.676 |     0.655 |          0.765 |             0.416 |               1527.76  |     0.009 |
| multi_ensemble        |    0.7   |    0.662 |     0.678 |          0.412 |             0.263 |               1091.58  |     0.115 |
| correlation_break     |    0.643 |    0.592 |     0.563 |          0.176 |             0.133 |                 99.047 |     0.014 |
| robust_z_max          |    0.625 |    0.574 |     0.535 |          0.353 |             0.231 |               1024.22  |     0.036 |
| sub_pca_max           |    0.601 |    0.556 |     0.518 |          0.294 |             0.227 |                169.933 |     0.307 |
| random                |    0.58  |    0.534 |     0.5   |          0     |             0     |                  0     |     0     |

## nab (52 cases)

| detector       |   vus_pr |   auc_pr |   auc_roc |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:---------------|---------:|---------:|----------:|---------------:|------------------:|-----------------------:|----------:|
| sub_iforest    |    0.302 |    0.271 |     0.619 |          0.675 |             0.321 |                  1.481 |     0.208 |
| sub_pca        |    0.277 |    0.249 |     0.591 |          0.687 |             0.282 |                  1.508 |     0.243 |
| uni_ensemble   |    0.216 |    0.2   |     0.557 |          0.494 |             0.336 |                  0.219 |     0.587 |
| matrix_profile |    0.216 |    0.202 |     0.516 |          0.05  |             0.041 |                  0.022 |     0.367 |
| cusum          |    0.184 |    0.167 |     0.542 |          0.561 |             0.384 |                  2.332 |     0.004 |
| robust_z       |    0.176 |    0.161 |     0.524 |          0.495 |             0.335 |                  0.228 |     0.012 |
| streaming_ewma |    0.174 |    0.16  |     0.523 |          0.522 |             0.372 |                  0.26  |     0.012 |
| kalman         |    0.172 |    0.158 |     0.533 |          0.544 |             0.464 |                  0.242 |     0.015 |
| bocpd          |    0.164 |    0.15  |     0.522 |          0.293 |             0.186 |                  0.115 |     0.498 |
| rate_of_change |    0.159 |    0.145 |     0.523 |          0.55  |             0.436 |                  0.305 |     0.004 |
| ewma           |    0.147 |    0.135 |     0.492 |          0.449 |             0.333 |                  0.102 |     0.004 |
| random         |    0.128 |    0.114 |     0.501 |          0.043 |             0.018 |                  0.013 |     0     |

## synthetic (3 cases) - smoke test, not used for defaults

| detector              |   vus_pr |   auc_pr |   auc_roc |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:----------------------|---------:|---------:|----------:|---------------:|------------------:|-----------------------:|----------:|
| mahalanobis           |    0.776 |    0.773 |     0.776 |          0.722 |             0.825 |                 47.22  |     5.669 |
| multi_ensemble        |    0.74  |    0.715 |     0.739 |          0.333 |             1     |                  0     |     6.378 |
| pca_spe               |    0.714 |    0.698 |     0.673 |          0.444 |             1     |                  0     |     0.03  |
| pca_t2_spe            |    0.642 |    0.619 |     0.59  |          0.5   |             0.99  |                  1.312 |     0.03  |
| streaming_mahalanobis |    0.574 |    0.519 |     0.556 |          0.5   |             0.917 |                  0.437 |     5.835 |
| isolation_forest_lag2 |    0.521 |    0.503 |     0.555 |          0.111 |             0.197 |                 41.536 |     1.01  |
| isolation_forest      |    0.518 |    0.502 |     0.557 |          0     |             0     |                  0     |     1.073 |
| correlation_break     |    0.505 |    0.47  |     0.499 |          0     |             0     |                  0     |     0.119 |
| robust_z_max          |    0.502 |    0.465 |     0.489 |          0     |             0     |                  0     |     0.42  |
| random                |    0.497 |    0.471 |     0.496 |          0     |             0     |                  0     |     0     |
| sub_pca_max           |    0.493 |    0.459 |     0.489 |          0     |             0     |                  0.874 |     5.601 |
