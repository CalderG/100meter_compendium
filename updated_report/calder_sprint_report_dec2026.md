
# <p style="text-align: center;">Exploration of predicting the placements in 100 meter races
</p>
<center>Calder Glass  

  
Seattle, WA

November 30th, 2026</center>
##### 


## Forewarning
Significant parts of the structure and text are derivative of an earlier report I wrote on 100 meter sprinting. Links to the repository containing the report and the scripts used in the process are provided [here](#references).


## Abstract


***


The 100 meter dash is the most notable event in Track & Field. At the same time, it's difficult to get a comprehensive record of results in the event. This report attempted to construct that record by collecting the data from the Track and Field statistics site known as Tilastopaja and forecast 100 meter times as well. A formula was used to correct the results for wind and altitude while the dates of each performance were converted into the 'datetime64' format required for a time series. Two datasets were constructed through resampling for weeks and months respectively. Both datasets were tested for stationarity through the Augmented Dickey Fuller (ADF) and Kwiatkowski–Phillips–Schmidt–Shin (KPSS) tests. Auto Regressive Integrated Moving Average (ARIMA), Seasonal Auto Regressive Integrated Moving Average (SARIMA), and Recurrent Neural Networks (RNN) models were fitted to the datasets and the performances of the metrics were recorded with the Root Mean Squared Error (RMSE) metric. The univariate SARIMA model fitted on the time series with a monthly resampling performed the best with an RMSE of 0.1120. After these initial tests that were apart of the Sprint Data Project from May to June 12th, 2026,  development into further cleaning and restructuring of the data took place from July 5th to October 28th, 2026. Then, efforts pivoted towards experimenting with additional types of machine learning models in order to see if the placements of athletes in 100 meter races could be achieved. After much testing, a tuned LightGBM model with the 'Learning to Rank' (lambdarank) objective was found to be the most effective model at predicting the winner, podium, and overall placements of sprinters in 100 meter races. In the process, shortcomings of the data such as lack of insight into the training and health statuses of sprinters became apparent in the noise generated in the predictions. Future development to improve or supersede the current model would need intel from the training programs of athletes and more accessible data on sprinters' velocities in every segment of their runs.

***

## Introduction

***

The 100 meter dash is an event in Track & Field where 8 to 10 athletes react to a starter's pistol and run 100 meters to a finish line. The version of the event with all male athletes is the 'marquee event' of Track & Field with the most viewers watching at high level competitions like the World Championships or Olympic Games. Outside of the aforementioned meets, male sprinters in the 100 meter dash run a mix of professional league, amateur, and national championship meets in order to have the chance to even reach the level of the World Championships or Olympic Games. 

As a result, these prior meets are significant in understanding how a given sprinter has become competitive at the world-level in the 100 meter dash. Unfortunately for the history of the event, not all performances are accredited with the same recognition by the governing body of Track & Field, World Athletics. In the present day, meet organizers have to register their meets with World Athletics in order for the performances to be recognized. When this responsibility isn't met, the athletic profiles of sprinters on World Athletics have [omissions](#references) for results that were otherwise legal, such as Tate Taylor's national under-20 100 meter dash record of [9.92 seconds](#references) at the 2025 UIL Texas State Track and Field Championships. World Athletics' record keeping has also struggled with past data, with results such as the 1995 USATF Men's 100 Meter Dash Final, despite meet documentation of those results having taken place. 

The initial ['Sprint Data Project'](#references) attempted to not only look at a more comprehensive history of the event, but to use that larger breadth of data in order to forecast sprint performances. Data was acquired from [Tilastopaja](#references), a Track & Field statistics site, via a paid subscription. To forecast future results in the 100 meter dash, SARIMA, ARIMA, and RNN models were deployed.

A challenge that became apparent during the Methodology section of the Men's 100m Sprint Historical Analysis report was the data's properties being incompatible with traditional time series models such as ARIMA or SARIMA. In particular, results from 1948 to 1956 were particularly sparse. After removal of sprints with no proper wind readings, altitudes, or placements, some of the aforementioned years did not have any 100 meter results to speak of. Even after 1956, there was still an issue of results being predominantly located in the third quarter of the year (July to September). Consequently, resampling the data to create a monthly frequency resulted in missing results, which would make it impossible to produce a performance metric such as the Root Mean Square Error (RMSE). 

***

## Data

***
The dataset of sprint performances is a combination of subsets of JSON files from [Tilastopaja](#references). Tilastopaja is a Track & Field statistics site hosted in Finland by Mirko Jalava since 1993. The site offers a paid subscription, which allows for users to access 'Deep Year Lists' that contain results for any Track & Field event for the given year. Through inspecting the website with Firefox, JSON files containing all men's 100 meter results from 1949 to 2025 were acquired. In the Men's 100m Historical Analysis Project, a python script titled 'sprintDataScrape.py', was constructed to read each JSON file and extract both the 'wind-legal' and 'wind-aided' tables of performances, where wind-legal results have a maximum allowable wind-reading of 2.0 meters per second, whereas wind-aided results have more than 2.0 meters per second of wind.

While wind-aided marks are [not eligible](#references) for record purposes, they can occur in both regular-season and championship level meets. Additionally, some of the venues where 100 meter races are held do not have the luxury of an enclosed stadium to block out strong tailwinds. Thus, the decision was made to include wind-aided results for accurate bookkeeping of sprinters' career progression in the dataset. 

A major goal of the Men's 100m Historical Analysis Project report was to try to compare the raw performances of sprinters. Conditions like altitude and wind speed are [beneficial](#references) for faster times. In order to control these factors, the variable 'time-corrected' was constructed using the following [formula](#references) to correct 100 meter times to a condition of 0 meters of altitude and 0.0 m/s of wind.
$$t_{w,h} * (1.027 - 0.027 * e^{-0.000125 * h} * (1 - ((w * t_{w,h}) / 100))^{2})$$

In this formula, $t_{w,h}$ is the 100 meter sprint time with the given altitude and wind speed, $h$ is the altitude in meters, and $w$ is the wind speed in meters per second. In order to supply the altitudes necessary for time correction, the venues of the performances were inputted into the [Geocoding API](#references) to extract latitude and longitude coordinates, which were then inputted into the [Free Elevation API Service](#references) to extract the altitudes in meters. 

The 'time-corrected' column was also used as an input for 'PersonalBest-Corrected' and 'SeasonalBest-Corrected' variables. These variables sort by the name of the sprinter and the date of their performance, then group by the name again in order to perform the Pandas 'cummin' function on the 'time-corrected' variable. These variables are significant to recording the progression of sprinters' performances because wind-aided times can be properly compared with wind-legal times. The 'corrected' variants of the 'PersonalBest' and 'SeasonBest' variables provide more data, which gives greater insight into how a 100 meter sprinter could've gone on to run a faster personal best or season best in the event.

The dates of the performances were converted from strings to 'datetime64' objects using the 'to_datetime' function from the Pandas package on the 'date' variable. This prepares each result for ARIMA Time Series analysis as the time input is supposed to be in the timestamp data type.

After the initial Men's 100m Historical Analysis Project was completed, a more thorough data cleaning was done. Races with more than 10 runners were checked for the actual races they were apart of. Rows that could not be substantiated were dropped, while other rows were partly-accurate and could be recovered when the original source of the given result was found. Formatting for the Rounds was developed into either 'Heats', 'Quarterfinals', 'Semifinals', and 'Finals'. The position 'pos' column was standardized to contain the athlete's placement in the race they were in followed by a letter ('h', 'q', 's', 'f') to signify the round and a round number of either '1' if it was the first race in a given round or no other races in the round existed or the round number. Additional metrics/variables were constructed to try to distinguish sprinters from each other. Some examples include moving averages for performances under finals only, median placement in an athlete's home country vs overseas, and cumulative averages. A variable that mostly affected the placement accuracy of higher level races such as World Championships and Olympics was an athlete's peaking ability. The general formula for a peaking ability was the following: $$\frac{\sum_{i} e^{-0.5 * (c - i)} * (x_{f,i} - x_{s,i})}{\sum_{i} e^{-0.5 * (c - i)}}$$

Where $c$ was the current year, $i$ is the given year in the summation for the athlete, $x_{f,i}$ is the athlete's performance in the most important final of the year $i$ (could be as far as the Olympic final or only so far as their national championships), and $x_{s,i}$ is the athlete's season best for the year $i$.

Variations of this formula were tested where the season best was replaced with an average of the athlete's top 3 performances, their median performance, their peaking ability was normalized to a z-score, etc. 

Ratings for sprinters were constructed using a modified version of the [Glicko-2](#references) system. These modifications included rating deviation growth due to inactivity, rating decay due to inactivity,  an increase in the significance of the opponents' strength in a given race, outcomes being averaged over a field, consistency of a sprinter in order to reduce the effects of por races, rating change caps, etc. These changes can be found in the source code in the [repository](#references).

The data ultimately decreased slightly to 381922 rows, where 80695 races out of 133187 total races and 31438 sprinters out of 34694 total sprinters were used in the statistical models.
***

## Methodology

***

Data was read into the script in the Men's 100m Historical Analysis Project titled 'sprintAnalysis.py'. Data science packages such as statsmodels, keras, skforecast, matplotlib, and plotly were included to execute the aforementioned models and visualize the discrepancies between forecasted times and actual times. Due to the scale of the data, graphing the time series caused the plotly package to crash. The performances were infrequent, especially in the first 10 years where races are sparse and harder to find historical records. As a result, two new datasets were created: 'monthly_minimum' and 'weekly_minimum'. The dimensions of the datasets consisted of 930 and 4040 performances respectively. Indexes for both datasets were set to the dates of the performances and were resampled into months and weeks respectively. Time interpolation followed by forwards and backwards fill methods were employed to simulate results when there were none. 

After time interpolation was complete, initial graphs were produced of the monthly and weekly resamplings of the data. To satisfy the first models, Auto Regressive Integrated Moving Average (ARIMA) and Seasonal Auto Regressive Integrated Moving Average (SARIMA), stationarity tests such as Augmented Dickey Fuller (ADF) and Kwiatkowski–Phillips–Schmidt–Shin (KPSS) were performed. Autocorrelation and Partial-Autocorrelation functions were performed on the 'time-corrected' column for both datasets in order to identify the *p* and *q* orders for the ARIMA and SARIMA models. The *p* order number corresponds to the lag number where the greatest decrease in partial-autocorrelation occurs, while the *q* order number corresponds to the lag number where the greatest decrease in autocorrelation occurs. For the aforementioned models, 'monthly_minimum' and 'weekly_minimum' were split into 80% training data and 20% testing data. The SARIMA model was only deployed on the monthly fastest times while the ARIMA model was deployed on both sets of fastest performances. Based on the results of the ADF and KPS tests, a differencing order of 1 was applied to the ARIMA model and tested in a number of combinations for the SARIMA model. Additionally, the SARIMA model was also tested with wind and altitude as exogenous/extra variables in order to test for any decrease in forecasting error when accounting for those factors in sprints. The SARIMA model's last test involved removing observations from before January 1st, 1960, for the purpose of removing some of the interpolative noise from the monthly training data. 

After the results of the SARIMA models were recorded, a Recurrent Neural Network (RNN) model was constructed on the weekly time series. A Long Short Term Memory (LSTM) layer was chosen for the recurrent layer and the model was used as an estimator in the *ForecasterRNN()* object. The weekly data was split into 80% training, 10% validation, and 10% testing. After running the initial predictions and fitting the forecaster on the training data, backtesting to refine the model was performed using the epoch before the epoch with the lowest validation loss. The root mean squared error was recorded as it represents the same units in seconds as the sprint times themselves, thus being the 'gap' in an actual 100 meter race. A number of follow up tweaks were performed including disabling refitting, changing the number of units in the dense layer from 64 to 128, tweaking the number of lags from 32 to 40, adding an exponential linear unit (ELU) activation function and subsequently another recurrent layer, adding more units to the dense/output layer, and a combination of some of the above tests. Each test's RMSE was recorded in order to determine which changes most significantly improved the performance of the model. 

The last model during the Men's 100m Historical Analysis Project to be tested was an Exponential Smoothing model on the monthly time series. The data was split the same as the prior models and a *seasonal_periods = 12* parameter was added. Like the other models, an RMSE was also recorded for measuring performance in terms of seconds.

I experimented with a variety of different approaches for predicting sprinter placements in 100 meter races such as gradient boosted trees (LightGBM, XGBoost, CatBoost), pairwise ranking models (Bradley-Terry, Plackett-Luce), and bayesian hierarchical models using PyMC and nutpie packages. 

The Optuna package provided Bayesian hyperparameter optimization in order to efficiently tune parameters in the gradient boosted trees and bayesian hierarchical models. Ultimately, the best performing models turned out to be a tie between a LightGBM model and a small Transformer model. The settings for those models will be provided in the following section.

***

## Results

***

The summary statistics of the weekly and monthly sprint time series data were similar for the faster times but varied more with slower times. Both datasets had a minimum time-corrected 100 meter time of 9.623, which is a correction of the 100 meter world record of 9.58. The weekly data had mean and median performances of 10.333 and 10.332 seconds respectively, which was slower than the monthly data's mean and median performances of 10.258 and 10.251 seconds. The differences became more apparent in the quartiles, where the weekly time series had lower and upper quartile times of 10.144 and 10.521 seconds to the monthly time series' 10.042 and 10.453 seconds. The contrast between the two datasets peaked with the maximum/slowest times, where monthly data had the slowest time at 11.149 seconds to the weekly data's 10.887 seconds.

After constructing the datasets for the fastest times each week and the fastest times each month, basic time series plots were graphed.


| Weekly Time Series     | Monthly Time Series    |
| ---------------------- | ---------------------- |
| ![Weekly Fastest Times Initial Time Series](report_images/weekly_initial_timeSeries.png)| ![Monthly Fastest Times Initial Time Series](report_images/fastest_corrected_monthly.png)|

The weekly sprint data isn't as sparse as the monthly data due to the higher frequency of resampling, but there is a clear negative trend from approximately 1958 onward. This trend was further confirmed after the Augmented Dickey Fuller (ADF) and Kwiatkowski–Phillips–Schmidt–Shin (KPSS) tests were performed on both datasets.



| Frequency of Time Series | Stationary Test | P-Value |
| --------| -----| -------- |
| Weekly  | ADF  | 0.000015 |
| Weekly  | KPSS | < 0.01
| Monthly | ADF  | 0.331698 
| Monthly | KPSS | < 0.01

In the ADF tests, p-values less than $\alpha = 0.05$ rejected the null hypothesis that a given time series had a unit root, which describes a time series with a non-constant mean and variance, thus not being stationary. In the KPSS tests however, p-values less than $\alpha = 0.05$ rejected the null hypothesis that a given time series was trend-stationary, thus suggesting that it was non-stationary. Thus, the weekly dataset demonstrated that the weekly fastest sprint times did not have a unit root but weren't trend statinoary, while the monthly dataset showed that the monthly fastest sprint times did not have a unit root and weren't trend stationary, which solidified the decision to difference both time series.

Before training the ARIMA and SARIMA models, the autocorrelation and partial autocorrelation functions were plotted in order to identify significant lags/time deltas where the largest decreases in autocorrelation and partial autocorrelation occurred respectively. 


| Weekly Time Series     | Monthly Time Series    |
| ---------------------- | ---------------------- |
| ![weeklyacf](report_images/weekly_autocorrelation.png)| ![acfmonthly](report_images/monthly_acf.png)|
| ![pacfweekly](report_images/weekly_pacf.png)| ![pacfmonthly](report_images/monthly_pacf.png)|

The weekly time series had its most significant dropoff in autocorrelation at the 1st lag, which also occurred for the monthly time series. In terms of the partial autocorrelations, both the monthly and weekly time series exhibited the biggest drop at the 2nd lag. Additionally, the monthly time series in particular showed seasonality every 12 lags, starting from lag 6. The autocorrelation and partial autocorrelation plots may have needed more lags in order to see the weekly seasonality. 

After splitting the two datasets into 80% training and 20% testing each, ARIMA $(p,d,q)=$ ARIMA $(2,1,1)$ models were fitted onto the training times before forecasting the remaining 20% of the sprint times.

| Weekly Time Series     | Monthly Time Series    |
| ---------------------- | ---------------------- |
| ![weeklyarima](report_images/weekly_arima_sprintTimes.png)| ![monthlyarima](report_images/monthly_arima_fastestTimes.png)|

The root mean squared errors of the two time series on the ARIMA model were also recorded.

| Frequency of Performances     | Root Mean Squared Error (RMSE)|
| ---------------------- | ---------------------- |
| Weekly Time Series| 0.3116|
| Monthly Time Series| 0.2010|

The measure of the average difference in seconds between the true fastest 100 meter times for each week and the forecasted times was 0.3116 seconds, while the difference between the true fastest 100 meter times for each month and the forecasted times was 0.2010 seconds.

The SARIMA models were ran on the monthly time series data only as the monthly data had the lower RMSE of the two.

The first SARIMA model was univariate, with no additional predictors to attempt to improve performance. It was attempted with different configurations of differencing, as the SARIMA model has a regular difference term 'd' and a seasonal difference 'D' term. The model with the best performance had a regular difference term and no seasonal difference term.


![sarima_univariate_regularDiff](report_images/sarima_univariate_regulardifference.png)

The root mean squared errors with all the differencing configurations attempted are provided below.

| Differencing Configuration     | Root Mean Squared Error (RMSE)|
| ---------------------- | ---------------------- |
| $D = 1,\ d = 1$ | 0.1219|
| $D = 0,\ d = 0$| 0.1213|
| $D = 0,\ d = 1$| 0.1120|
| $D = 1,\ d = 0$| 0.1125|

The next SARIMA model was exogenous, where the 'wind' and 'altitude' predictors were included in the model to test for any performance improvements. In contrast to the 'time-corrected' column, these predictors were interpolated barycentrically so as to stay close to existing wind speeds and altitudes. The same configurations of differencing terms were tested with this model as with the univariate SARIMA model.

![sarima_exo_seasonalDiff](report_images/sarima_exo_seasonalDifference.png)

| Differencing Configuration     | Root Mean Squared Error (RMSE)|
| ---------------------- | ---------------------- |
| $D = 1,\ d = 1$ | 0.1860|
| $D = 0,\ d = 0$| 1.086|
| $D = 0,\ d = 1$| 0.2504|
| $D = 1,\ d = 0$| 0.1325|

The final model that was tested was a Recurrent Neural Network using the Long Short Term Memory (LSTM) recurrent layer. A number of different tests were performed to try to optimize the model to produce as low a root mean squared error as possible. The data in question was the weekly fastest times and they were split into 80% training, 10% validation, and 10% testing. The results of those tests and the graph of the model with best performing forecasts are provided below.

![bestrnnsofar](report_images/best_weekly_rnn_soFar.png)

| Test| Key Details/Differences | Root Mean Squared Error (RMSE)|
| ---------------------- | ---------------------- | ---------------------- |
| **1**| **Baseline:** 32 Lags, Hyperbolic Tangent (tanh) activation function, 64 recurrent units, 64 dense units, and refitting was set to *True*.| 0.222
| **2**| Refitting was set to *False*.| 0.295
| **3**| Increased number of recurrent units to $128$ and reverted the previous test.| 0.213 
| **4**| Increased lags to $40$ and reverted the previous tests.| 0.207
| **5**| Added an Exponential Linear Unit activation (elu) function to the recurrent layers and a corresponding $64$ units to that layer. Reverted all previous tests.| 0.174
| **6**| Combination of tests $4$ & $5$.| 0.163
| **7**| Kept the configuration of test $6$ and added $32$ units to the dense layer as a vector: $[64,32]$.| 0.177
***

### LightGBM & Transformer Model Results

The placement models were trained on races from 1980 to December 31st, 2022, validated on the races of 2023, and tested on the races from January 1st, 2024 onward.  The transformer treats each race as a set of athletes. A 2-layer multi-layer perceptron (MLP) encodes each athlete's features into an embedding, and transformer layers with 4 attention heads let each athlete's embedding attend to the rest of the field. The transformer was trained on a combination of the Plackett-Luce negative log-likelihood (a listwise ranking loss) and a regression on each athlete's time relative to the race's mean time. Both models used only the features known before each race.

#### Settings chosen

The transformer's settings and its number of features were chosen with Optuna on the 2023 validation races, where the features were ranked by information gain. The LightGBM model's settings came from the best LightGBM tuning trial (dart trial #68) and were refitted on the same features and races. The first group of settings exists in both models, while the other two groups belong to only one model each.

| Setting | Small Transformer | LightGBM v3 w/ peaking |
| ---------------------- | ---------------------- | ---------------------- |
| ***Both models*** | | |
| Features used | 38 of 38 (top by information gain) | All 38 |
| Ranking loss | Plackett-Luce negative log-likelihood | LambdaRank (NDCG@3) |
| Learning rate | 0.000416 (AdamW) | 0.274 |
| Training length | 7 epochs (early stopping on validation) | 550 trees (no early stopping) |
| Regularization | Weight decay 0.00406, dropout 0.0362 | L1 1.34, L2 3.78 |
| ***Small Transformer only (chosen by Optuna)*** | | |
| Embedding size | 96 | — |
| Encoder hidden layer (× embedding) | 2 | — |
| Transformer layers | 3 | — |
| Feed-forward size (× embedding) | 2 | — |
| Athletes per batch (approximately) | 1,024 | — |
| Relative-time loss weight | 0.732 | — |
| ***LightGBM v3 w/ peaking only (dart trial #68)*** | | |
| boosting | — | dart |
| drop_rate | — | 0.0223 |
| num_leaves | — | 12 |
| min_data_in_leaf | — | 744 |
| feature_fraction | — | 0.894 |
| min_gain_to_split | — | 0.00038 |
| path_smooth | — | 5.12e-07 |
| max_bin | — | 511 |
| linear_tree | — | off |
| extra_trees | — | on |
| data_sample_strategy | — | goss |
| top_rate | — | 0.418 |
| other_rate | — | 0.261 |
| monotone | — | times + rating |
| monotone_constraints_method | — | advanced |
| monotone_penalty | — | 0.659 |
***
#### Test results

The two models were scored on the same test races alongside three simple baselines: a random order, the athletes' personal bests before the race, and their Glicko ratings before the race. Placement accuracy is the share of test athletes whose predicted place was their actual place. Winner accuracy is the share of races whose predicted winner won. Podium accuracy is the share of predicted top 3 places that went to an athlete who finished in the top 3, in races of 4 or more athletes. Whole race is the share of races with every place predicted correctly.

| Model | Placement Accuracy | Winner | Podium | Whole Race | Place RMSE | Place MAE | Validation |
| ---------------------- | ---- | ---- | ---- | ---- | ---- | ---- | ---- |
| Small Transformer | **48.87%** | 68.2% | **79.9%** | 36.0% | **1.28** | 0.79 | **49.70%** |
| LightGBM v3 w/ peaking | 48.82% | **68.4%** | 79.6% | **36.3%** | 1.29 | 0.79 | 48.94% |
| Baseline: random order | 23.79% | | 55.1% | | 2.28 | 1.67 | |
| Baseline: personal best before the race | 42.01% | 60.7% | 74.9% | 31.8% | 1.51 | 0.98 | |
| Baseline: Glicko rating before the race | 45.31% | 64.9% | 77.5% | 33.2% | 1.39 | 0.88 | |
***


#### Placement accuracy by the number of athletes in the race:

| Model | 2 | 3 | 4–5 | 6–8 | 9+ |
| ---------------------- | ---- | ---- | ---- | ---- | ---- |
| Small Transformer | 73.5% | 60.6% | **50.1%** | **38.3%** | 30.6% |
| LightGBM v3 w/ peaking | **74.7%** | 60.6% | 49.8% | 37.9% | **30.8%** |
| Baseline: personal best | 71.2% | 55.0% | 42.6% | 30.0% | 24.0% |
| Baseline: Glicko rating | 70.7% | 57.4% | 45.9% | 34.8% | 26.7% |
***
#### Winner accuracy by the number of athletes in the race (random guessing gets 1 in the number of athletes):

| Model | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9+ |
| ---------------------- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- |
| Small Transformer | 74.0% | 69.0% | **68.7%** | **64.3%** | **62.7%** | 63.2% | 63.2% | **61.7%** |
| LightGBM v3 w/ peaking | **75.1%** | 69.0% | 68.5% | 63.5% | 62.1% | **63.8%** | 63.2% | 60.9% |
| Baseline: personal best | 71.6% | 63.8% | 59.7% | 54.9% | 51.4% | 49.7% | 49.4% | 47.5% |
| Baseline: Glicko rating | 71.1% | 66.1% | 64.7% | 61.0% | 59.9% | 59.8% | 58.4% | 57.1% |
| Test races | 5,679 | 3,545 | 2,590 | 2,079 | 1,924 | 1,726 | 1,570 | 261 |
***
#### Placement accuracy at championships. The Olympic Games, World Championships and Olympic Trials had few races from 2024 to 2025, so their figures rest on about 100 athletes each:

| Model | National Championships | Olympic Games | World Championships | Olympic Trials | All Other Races |
| ---------------------- | ---- | ---- | ---- | ---- | ---- |
| Test races (athletes) | 1,004 (5,190) | 18 (132) | 14 (99) | 13 (92) | 18,325 (75,920) |
| Small Transformer | 52.1% | **47.0%** | 42.4% | **41.3%** | **48.7%** |
| LightGBM v3 w/ peaking | 52.1% | 37.9% | **44.4%** | 38.0% | 48.6% |
| Baseline: personal best | 42.3% | 31.1% | 29.3% | 35.9% | 42.0% |
| Baseline: Glicko rating | 48.5% | 37.1% | 33.3% | 32.6% | 45.1% |
| Baseline: random order | 19.3% | 13.6% | 14.1% | 14.1% | 24.1% |
***
#### Winning and making the podium (top 3, in races of 4 or more) were also scored as yes/no predictions. The ROC-AUC is the share of pairs of a winner (or podium finisher) and another athlete in the same race where the model scored the winner (or podium finisher) higher.

| Model | Win ROC-AUC | Win Precision | Win Recall | Win F1 | Podium ROC-AUC | Podium Precision | Podium Recall | Podium F1 |
| ---------------------- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- |
| Small Transformer | 0.846 | 0.682 | 0.673 | 0.677 | **0.845** | **0.799** | **0.792** | **0.796** |
| LightGBM v3 w/ peaking | 0.846 | **0.684** | **0.675** | **0.679** | 0.843 | 0.796 | 0.789 | 0.792 |

#### Championship finals

Each championship final in the test races was also predicted with win and podium probabilities. The transformer's Plackett-Luce scores give each athlete's chance of winning and of finishing in the top 3, rescaled on the 2023 validation races. LightGBM v3 w/ peaking's predicted places are from a refit of its latest run.

| Championships | Finals | Transformer: Predicted Winner Won | Transformer: Predicted Top 3 in the Top 3 | LightGBM: Predicted Winner Won | LightGBM: Predicted Top 3 in the Top 3 | Actual Winner's P(win), Mean |
| ---------------------- | ---- | ---- | ---- | ---- | ---- | ---- |
| Olympic Games, World Championships and Olympic Trials | 4 | 50.0% | 75.0% | **75.0%** | 75.0% | 45.1% |
| National championships | 201 | **74.1%** | **82.8%** | 72.6% | 81.8% | 62.9% |



***

## Conclusion

The primary objective of this report was to attempt to accurately forecast the fastest 100 meter times in relation to the actual times. After creating separate datasets for monthly fastest times and weekly fastest times via resampling and interpolation, Auto Regressive Integrated Moving Average (ARIMA), Seasonal Auto Regressive Integrated Moving Average (SARIMA), and Recurrent Neural Network (RNN) models were fitted onto the datasets. The performances of those models were measured with the Root Mean Squared Error (RMSE) metric. 

After evaluating the performances of all the above models, the univariate SARIMA model with a regular differencing term of $1$ performed the best with an average difference in seconds between the true fastest 100 meter times for each month and the forecasted times of $0.1120$ seconds. This result was a surprise for several reasons as one initial prediction was that the univariate SARIMA model with the seasonal differencing term of $1$ would perform better because the time series had demonstrated seasonal patterns in the autocorrelation. Additionally, the RNN had a larger time series with $4040$ observations, which should've provided the training data to forecast more effectively than the univariate SARIMA model. It's possible that the increase in time interpolation involved with the weekly time series compared to the monthly time series contributed to a higher RMSE.

This project will be reiterated on in the future through more research on improvements for the models in this report, additional models to test on the time series data, and the development of a Bayesian Network. Relevant to the third proposal, a longterm goal of this project is to construct a Bayesian Network to visualize the probability for a sprinter to win a race or major championship race. In the network, each node would represent a different sprinter with their predictors as statistics. These statistics could range from the athlete's season best to the win-loss record versus their competitors. The purpose of the historical data will grow from forecasting future times to ranking sprinters based on multiple predictors.

### Update & Reflection

The goals at the end of the conclusion were achieved to a degree. Additional models were not tested on time series data as it was ultimately too sparse and infrequent to be a proper measure of forecasting future results. A bayesian network wasn't tested but a Bayesian Hierarchial model was tested on the data, but the performance was ultimately worse than the LightGBM and Transformer models despite the tuning that had gone into it. A network of sorts was created in the Head-To-Head Network, which can be seen on the website as it stands now. Win-loss records were developed in this network and sprinters were eventually ranked based on modified Glicko ratings. 

In terms of the predictive models, at the end of the day there is only so much performance that can be squeezed out. At the professional level, sprinters are not incentivized to run double-digits of track meets unless the pay is worth it, and the central nervous system (CNS) in these sprinters is difficult to balance, so most effort is focused on the actual championships (National, World, Olympics, etc.) rather than the regular meets themselves. This can lead to sprinters running a relatively low number of meets such as Kishane Thompson in 2024, which can cause the model to struggle to accurately predict where they might finish in a major final. Outside of the professional level, there are issues of injuries and poorly tabulated results for sprinters. Track is not a closed-structure sport league like the NBA where injuries are reported in the press before a game is about to start. Most injuries are told through sources close to a given athlete or training group. If a training group or athlete keeps their health status private, it becomes near impossible to figure out whether an absence from the track is a case of injury or whether recent results were run under injuries. This statistical noise can distort the form of a given sprinter and is a significant concession that the model(s) have to make. In terms of tabulated results, getting proper results in terms of placements, times, and wind at the collegiate and high school (or any nation's equivalent) is dependent on meet organizers following the standards necessary for the results of their meet to appear on websites such as AthleticNet. If these standards are not met, then many races that could better outline the form of a given athlete are invisible to the model. On top of that, the absence of such websites for older results, especially from the 80s to the mid 2000s, means that the histories of entire careers are dependent on fringe websites or any leftover meet documents that weren't discarded. This is a large reason why the training data starts in 1980 and not earlier, as there is no discernible standard of recordkeeping present in older races from the 1930s, 40s, 50s, 60s, 70s, etc. 

The last issue that may have affected the placement accuracy not reaching 50% is the lack of split data during the races. Split data would consist of velocity splits through 10 meter splits of the race. A result in a database on its own does not elucidate the race model of the given athlete. An athlete who accelerates incredibly well but struggles to maintain speed could produce the same time as one who is sluggish in the first 30 meters but can hit and maintain a higher top speed to the same time. If this data was easily available or easier to create from race footage, it could become possible to observe race patterns in athletes' careers and use those patterns to make stronger predictions on their race placements. 

In the long term, the accuracy may improve due to the benefit of a greater chunk of the training data being built in a post-AthleticNet/standardized recordkeeping of races, more race footage, and a method to reliably perform frame by frame analysis for all the athletes in a race in order to get accurate splits for velocity. It doesn't seem likely that coverage of injuries will increase when every competitor needs every mental advantage possible before the gun goes off. The LightGBM and Transformer code can be found in the repository.

***

## Appendix

***
### ARIMA Code:
<img src="report_images/arima_code_appendix.png" width="300" height="200">

### SARIMA Code:
<img src = "report_images/sarima_code_appendix.png" width = "400"
height="180">

### RNN Code:
<img src="report_images/rnn_code1_appendix.png" width="400" height="200">
<img src="report_images/rnn_code2_appendix.png" width="400" height="200">
<img src="report_images/rnn_code3_appendix.png" width="400" height="200">


***

## References

[1] Monaco. 2026. *U20 100 Metres Men*: <https://worldathletics.org/records/all-time-toplists/sprints/100-metres/all/men/u20?regionType=countries&region=usa&timing=electronic&windReading=regular&page=1&bestResultsOnly=true&firstDay=1899-12-31&lastDay=2026-06-04&maxResultsByCountry=all&eventId=10229630&ageCategory=u20>  
[2] Texas. Will Grundy. 2026. *UIL State Track and Field State Championships 2025*: <https://tx.milesplit.com/meets/660960-uil-state-track-and-field-state-championships-2025/results/1165932/formatted>  
[3] Mirko Jalava. 2026. *Tilastopaja*: <https://www.tilastopaja.info/>  
[4] Monaco. 19.3.2026. *COMPETITION RULES*: <https://worldathletics.org/about-iaaf/documents/book-of-rules>  
[5] Nicholas P. Linthorne. Brunel University London, Uxbridge, United Kingdom. June 14-18, 2017. *EFFECT OF ALTITUDE ON 100-M SPRINT TIMES: AN ANALYSIS OF RACE
TIMES FROM THE FINALS AT MAJOR CHAMPIONSHIPS*: <https://commons.nmu.edu/cgi/viewcontent.cgi?article=1277&context=isbs>  
[6] Jonas Mureika. *"Back of the envelope" wind and altitude correction for 100 metre sprint times*. 22.6.2000:
<https://arxiv.org/pdf/physics/0006057>  
[7] 2026, *Geocoding API*: <https://geocode.maps.co/>  
[8] Frank Vilzaro Dixon. *Free Elevation API Service*. Switzerland & France. 2024: <https://www.elevation-api.eu/>  
[9] Calder Glass. University of California, Santa Barbara. June 12th, 2026. *Men's 100m Sprint Historical Analysis Report*: https://github.com/CalderG/sprintDataProject/blob/main/report_files/Sprint%20Data%20Project%20-%20Final%20Report.pdf    
[10] Calder Glass. University of California, Santa Barbara. May - June 12th, 2026, *sprintDataProject*: https://github.com/CalderG/sprintDataProject    
[11] Mark E. Glickman. Boston University. March 22nd, 2022. *Example of the Glicko-2 System*: https://www.glicko.net/glicko/glicko2.pdf

