# Prior work on locating house numbers from street-level imagery

Date: 2026-12-02
Status: research note written after Stage 2 of the street-reading plan failed its gate
(2026-12-02). No code or plan changed. Every claim below was read at the primary source
on 2026-12-02; claims that could not be verified are marked as such or omitted.

## 1. Question and scope

What does prior work say about (a) placing house numbers, door plates or entrances in the
world from street-level imagery, (b) recovering facade geometry or object distance from a
single street-level view, and (c) associating the same object across viewpoints and
triangulating it? Which methods, assumptions and accuracy figures bear on S3 to S5 of
`docs/agents/street-reading-plan.md`, given the fixed constraints (Street View Static API
only, 640 px, FOV 20 floor, newest panorama only as the plan assumes, autonomous output)?
Section 6 maps the findings onto the eight failure hypotheses and the four ideas under
discussion. "Inference" marks our own reasoning; everything else is quoted or paraphrased
from the cited source.

## 2. What Google exposes through the Street View Static API and metadata

| Item | Documented text (verbatim) | Source |
|---|---|---|
| Image size | "Street View Static API images can be returned in any size up to 640 x 640 pixels." | usage-and-billing |
| `heading` | "Accepted values are from 0 to 360 ... If you don't specify a heading, a value is calculated that directs the camera towards the specified location, from the point at which the closest photograph was taken." | request-streetview |
| `fov` | "(default is 90) determines the horizontal field of view of the image expressed in degrees, with a maximum allowed value of 120." No minimum is stated. | request-streetview |
| `pitch` | "(default is 0) specifies the up or down angle of the camera relative to the Street View vehicle. This is often, but not always, flat horizontal." | request-streetview |
| `radius` | "(default is 50) sets a radius, specified in meters, in which to search for a panorama, centered on the given latitude and longitude." | request-streetview |
| `source` | "default uses the default sources for Street View ... google limits searches to official Google collections. outdoor limits searches to outdoor collections." | request-streetview |
| Snapping | "The Street View Static API snaps to the panorama photograph closest to the location. ... When you provide latitude and longitude coordinates, the API searches a 50 meter radius for a photograph closest to the location. Because Street View imagery is periodically refreshed, and photographs may be taken from slightly different positions each time, it's possible that your location may snap to a different panorama when imagery is updated." | request-streetview |
| `pano` | "Panoramas may change ID over time, so don't persist this ID." | request-streetview |
| Metadata fields | "the latitude and longitude coordinates, the panorama ID, the date the photo was taken, and the copyright information for the image." Example response: `copyright`, `date`, `location {lat, lng}`, `pano_id`, `status`. | metadata |
| Metadata cost | "Street View Static API metadata requests are available at no charge. No quota is consumed when you request metadata." | metadata |
| Metadata accuracy | "When making Street View imagery metadata requests, the panorama imagery is accurate to 50 meters." (This is the only accuracy statement in the Static API docs; it does not define what is accurate to 50 m.) | metadata |
| Date granularity | "the date field for some panoramas contains a year and month, while for others it contains just the year." | metadata |
| Metadata and view parameters | "for metadata requests, the API ignores the optional parameters and their values." | metadata |

Sources: https://developers.google.com/maps/documentation/streetview/usage-and-billing,
https://developers.google.com/maps/documentation/streetview/request-streetview,
https://developers.google.com/maps/documentation/streetview/metadata (all accessed 2026-12-02).

What the Maps JavaScript API documents, which tells us what geometry Google exposes at all
(https://developers.google.com/maps/documentation/javascript/reference/street-view-service
and .../reference/street-view, accessed 2026-12-02):

- `StreetViewLocation.latLng`: "The latlng of the panorama." `StreetViewPanoramaData.links`:
  "Specifies the navigational links to adjacent panoramas." `StreetViewLink.heading`: "The
  heading of the link." `imageDate`: "The date string is in the form YYYY-MM."
- `StreetViewTileData.centerHeading`: "The heading (in degrees) at the center of the panoramic
  tiles." `StreetViewPov.pitch`: "The camera pitch in degrees, relative to the street view
  vehicle."
- `StreetViewLocationRequest.preference`: "the one nearest to the provided location, or the
  best one within the radius."
- The words roll, tilt and depth do not appear on either reference page; altitude, camera
  height and accuracy do not appear on the street-view-service page.

Not exposed anywhere in the official documentation read: a depth map, camera roll or tilt,
camera height, position or heading accuracy, panorama pixel resolution, historical panoramas.
The JavaScript API exposes adjacency (`links`) and `centerHeading`; the Static API metadata
does not, so `panoramas.py` probes along the road instead. The panorama's native resolution
is documented only in third-party papers: the tile pyramid runs "to 13312*6656 in level 5 for
covering the field of view of 360° in horizontal" (Tsai and Chang 2012, below), which is
36.98 px per degree and matches the plan's "about 37 px per degree".

Google's own depth data: Project Sidewalk reports "Google no longer provides depth data for
any city." (issue opened 2020-11-17,
https://github.com/ProjectSidewalk/SidewalkWebpage/issues/2374). The depth that the
undocumented photometa response still carries "is Google's plane-based model of the scene, not
a measurement of it", "Vehicles, people, and vegetation are absent", and "facades from
re-captures of the same street differ by a couple of metres"
(https://github.com/ProjectSidewalk/sidewalk-panorama-tools/blob/master/docs/depth.md).
The plan rules this endpoint out as scraping; it is recorded here only to show that even
Google's depth is a plane model, not a survey.

Terms (quoted, not interpreted). Google Maps Platform Terms of Service, section 3.2.3
"Restrictions Against Misusing the Services" (page states "Last modified August 26, 2026"):
"(a) No Scraping. Customer will not export, extract, or otherwise scrape Google Maps Content
for use outside the Services. For example, Customer will not: (i) pre-fetch, index, store,
reshare, or rehost Google Maps Content outside the services; (ii) bulk download Google Maps
tiles, Street View images, geocodes, directions, distance matrix results, roads information,
places information, elevation values, and time zone details; (iii) copy and save business
names, addresses, or user reviews; ..." and "(c) No Creating Content From Google Maps Content.
Customer will not create content based on Google Maps Content. For example, Customer will
not: ... (v) construct an index of tree locations within a city from Street View imagery; ...
or (vii) use Google Maps Content to improve machine learning and artificial intelligence
models, including to train, test, validate or fine-tune the models."
(https://cloud.google.com/maps-platform/terms, accessed 2026-12-02). The Service Specific
Terms (https://cloud.google.com/maps-platform/terms/maps-service-terms, "Last modified
November 24, 2026") mention Street View only in "3. Google ID Caching": "Customer may cache
... (b) pano_ID, from Street View Static API".

## 3. House-number and address geocoding from street imagery

| Work | Method | How the number was placed in the world | Views | Figures | What they had that we lack |
|---|---|---|---|---|---|
| Netzer et al. 2011, SVHN | Digit recognition dataset | Not placed. "SVHN is obtained from house numbers in Google Street View images." Formats: full numbers with character boxes; 32x32 crops. | 1 | 73,257 train, 26,032 test, 531,131 extra digits | Nothing relevant; no coordinates |
| Goodfellow et al. 2013 (arXiv 1312.6082) | One CNN transcribes a 128x128 crop | Input is already localised: "transcribe an address number from a geo-located patch of pixels and associate the transcribed number with a known street address". Boxes: "We use an automated method (beyond the scope of this paper) to estimate the centroid of each house number". | 1 per crop; "each street number may have been photographed many times" | SVHN 96% sequence accuracy; internal set 91%, "coverage of 83% with 99% accuracy, or 89% coverage at 98% accuracy"; "close to 100 million physical street numbers at operator level accuracy" | Geo-located patches from an internal detector, the full worldwide corpus, a known address to associate with; coverage is per image, not per address |
| Google Research blog 2017 (Ibarz, Banerjee) | Street-name and number extraction | Not described: no mention of 3D, depth or triangulation. "Today, over one-third of addresses globally have had their location improved thanks to this system." "allows us to create new addresses directly from imagery" | "Up to four views of the same sign are provided." (street-name signs only) | Brazil: "improved more than 90% of the addresses" | 80 billion images; multi-view sign crops prepared upstream |
| Wojna et al. 2017 (arXiv 1704.03549) | Attention OCR on FSNS | No house numbers, no geocoding. "In the FSNS dataset, we have four views for each input sign, each of size 150x150." | 4 | 84.2% on FSNS | Pre-associated multi-view crops |
| Google patent US7917286B2 (filed 2005) | Database-assisted OCR | "a GPS location is calculated for every 3 meters of the actual street"; address range estimated from camera GPS; recognised number gets "the known GPS coordinate(s) associated with that image"; claimed "reasonable accuracy (e.g., +/-1 to 2 meters)"; "digits only" lexicon for street numbers | 1 | None (method only) | Address range database |
| Google patent US8031940B2 (filed 2006) | OCR with ranging data | "range sensors can be used to gather three-dimensional range data for each captured image"; "Planar regions include, for example, building facades where text is often located"; for "building identifiers (e.g., name, address number), the candidate text regions outside of a predetermined range criteria are eliminated"; block "from '100' to '200' ... GPS coordinates can be calculated at every intermediate point using linear interpolation" | 1 | None | Lidar range data per image |
| Google patent US8577604B1 (filed 2011) | Map coordinates from images | "Depth maps ... based on laser depth detection or displacement of the business between two images"; distance along the camera direction from camera GPS; "surface depth may be estimated to a fixed depth of a few meters, for example 10 meters or less" when no depth; "locations may be averaged together to greatly increase the accuracy" | 1 or more | None | Depth maps |
| Google patent US8938091B1 (filed 2013) | Image matching across reference systems | "if a matching object is found in different places in different images from different camera angles and camera positions, the latitude/longitude of the object may be determined with more precision"; depth map "defines the latitude/longitude/altitude position of each object at each pixel"; geocoder fallback "halfway between the two known latitude/longitude positions" | 2 or more | None | Depth maps, listing data |
| Google patent US9436886B2 (priority 2010) | Building-number recognition near an address | Compares the read value to "a range of building numbers that are expected to be near the geographical location at which the street level image was captured"; "By using a range, the system and method may select image portions containing building numbers even where the extrapolation of the address' latitude/longitude position was inaccurate"; depth map per pixel; human operator confirms | 1 | None | Depth maps, address ranges, human confirmation |
| Tasyurek and Ozturk 2023, PeerJ CS 9:e1453 | YOLOv5 on 3,627 geotagged municipal photos (Kayseri) | "The location of the point where the photo was taken is accepted as the location of the house number." | 1 | F1 0.972 (detection only) | Nothing; they skipped localisation |
| Liu et al. 2014, "Entrance Detection from Street-View Images" (CVPR SUNw) | Candidate extraction, classifier, MCMC fusion over views | "Using calibration information, we back-project entrance candidates cn from multiple views to the same facade." Two true entrances must be at least "tau1 = 1.5(meter)" apart. Facade masks "generated via LiDAR". | Multi | "precision of 70% at a recall of 70%" on 250 panoramas of 1016x1016 | Calibrated cameras, lidar facade masks, known facade plane |
| Mapillary and Overture, "Automatically Detecting Building Entrances" (blog, 2026-01-14) | YOLOv8 on 750 images (San Francisco) | "Using the camera's GPS position and viewing direction, we cast a ray outward from the camera through the detected doorway"; "remaining distance error arises from estimating depth from a single image"; "each prediction point is matched to the building outline it most plausibly lies on" | 1 per detection | "Precision: 83.3%", "Recall: 62%", "average localization error: 4.26 m" (50 entrances) | Overture building footprints |
| Sharifi Noorian et al. 2020 (ICMR), storefronts | Detector plus OCR for type; ray to OSM facade | "we trace a ray starting from the location of the camera lc and going with the heading of the bounding box h ... All the segments (facades) close ... to the camera location lc are selected ... The segment with the minimum dcs is the facade having the targeted storefront." Multiple views merged by location density, not by text. | 1 per detection | No metre error reported | OSM building footprints |
| Project Sidewalk (Saha et al. 2019, CHI; GitHub docs) | Crowd labels on GSV panoramas | 2017 to 2020: "(i) the panorama's 3D-point cloud data, which is obtained by LiDAR on the GSV cars; (ii) the lng,lat coordinate of the GSV car; and (iii) the ximg,yimg position of the label". Since 2021: flat ground plus calibrated camera height "h = 2.341219672825709 m", distance capped at 50 m. | 1 | Median error on held-out 2021 split: naive 4.84 m, calibrated 1.38 m; 0.40 m against fresh GSV depth truth | Depth until Nov 2020; labels with depth truth to calibrate h |
| Ho et al. 2023, ELEV-VISION (arXiv 2306.03050) | Door segmentation for floor elevation | Door search window "±45 degrees from the bearing angle of the house"; distance from "the depthmap paired with the Google Street View image" (256x512, decoded with GSVPanoDepth) | 1 | "The research area contains 483 houses." "197 (48.17%) houses' front doors were visible." LFE MAE 0.190 m | Panorama depth maps |
| Laumer et al. 2020 (ISPRS J; arXiv 2002.01708), trees from addresses | Detector; flat-ground projection; address as search anchor | "we download Google street-view panoramas within a 50 meter radius around each address coordinate"; "With an average camera height above ground of 3 meters"; "we assume that the terrain is locally flat and that the camera is levelled against the ground (pitch = 0)"; "we project each individual detection to geo-coordinates with the center point of the bottom line per bounding box" | Multi, merged by position | No metre error; only a 50 m match threshold | Nothing we lack; GSV pose called "only coarse, inaccurate pose information" |

Sources: http://ufldl.stanford.edu/housenumbers/ ; https://arxiv.org/abs/1312.6082 (PDF read);
https://research.google/blog/updating-google-maps-with-deep-learning-and-street-view/ ;
https://arxiv.org/abs/1704.03549 ; https://patents.google.com/patent/US7917286B2/en ;
https://patents.google.com/patent/US8031940B2/en ; https://patents.google.com/patent/US8577604B1/en ;
https://patents.google.com/patent/US8938091B1/en ; https://patents.google.com/patent/US9436886B2/en ;
https://pmc.ncbi.nlm.nih.gov/articles/PMC10403189/ ;
https://vision.cs.uiuc.edu/~vhedau2/Publications/SUNw-2014_entrance_detection.pdf ;
https://blog.mapillary.com/update/2026/01/14/detecting-building-entrances ;
https://repository.tudelft.nl/file/File_33275dcf-15a4-4934-b1e6-932c511986c5 ;
https://makeabilitylab.cs.washington.edu/media/publications/Saha_ProjectSidewalkAWebBasedCrowdsourcingToolForCollectingSidewalkAccessibilityDataAtScale_CHI2019.pdf ;
https://github.com/ProjectSidewalk/SidewalkWebpage/blob/develop/docs/label-latlng-estimation.md ;
https://arxiv.org/abs/2306.03050 ; https://arxiv.org/abs/2002.01708 (all accessed 2026-12-02).

Reading of the table. Every system that placed a number or a door in the world had one of
three things we do not: a depth source (Google lidar depth maps, the GSV depth map until
2020), a known facade line from footprints (OSM, Overture, lidar masks), or a known address
to associate the reading with. Google's published house-number work (Goodfellow 2013, blog
2017) describes reading, not placement; placement is in the patents and relies on depth maps
or address ranges. No paper was found that places a house number from a single Street View
image without depth or footprints and reports a positional error. No paper was found that
reports results for Portugal or any other European country, and none measures the fraction
of addresses whose number is readable from street imagery; the closest figure is the 48.17%
of houses whose front door was visible in Ho et al. 2023.

## 4. Monocular facade geometry from a single street-level view

Single-view metrology. Criminisi, Reid and Zisserman 2000 recover "3D affine measurements
... from a single perspective view of a scene given only minimal geometric information
determined from the image. This minimal information is typically the vanishing line of a
reference plane, and a vanishing point for a direction not parallel to the plane." Results are
"(i) ... the distance between planes parallel to the reference plane (up to a common scale
factor); (ii) ... area and length ratios on any plane parallel to the reference plane; (iii)
... the camera's location" (https://www.robots.ox.ac.uk/~vgg/publications/2000/Criminisi00a/,
accessed 2026-12-02). One known length (camera height or a door height) fixes the scale.
Inference: on an FOV 20 tile a facade shows few long lines, so vanishing points are weak;
the known heading and pitch give the horizon instead, which is what the flat-ground methods
below use.

Facade planes from one image. Pan, Hebert and Kanade 2015 reconstruct facades "using a set
of planes mutually related by 3D geometric constraints", with a fixed camera height ("hg is
assumed to be 1.6m") and accuracy reported as log depth error on Make3D, not in metres
(https://www.cv-foundation.org/openaccess/content_cvpr_2015/papers/Pan_Inferring_3D_Layout_2015_CVPR_paper.pdf).
Yuan and Cheriyadat 2016 register GSV images to "building footprints from 2D maps" (OSM) and
"assume that camera position errors are mainly in a horizontal plane"; the facade geometry
comes from the map, not the image (https://arxiv.org/abs/1601.07630). FloorLevel-Net reports
why vanishing-point rectification of GSV facades fails: "RANSAC rectification is constrained
to street views with only a single facade" and "buildings in modern cities may contain facades
without obvious line segments" (https://arxiv.org/abs/2107.02462). No primary source was
found that estimates the facade line from a single GSV image and reports a metric error.

Metric monocular depth. Reported errors on outdoor benchmarks and on real street imagery:

| Model | Needs focal length | KITTI AbsRel / RMSE (m) | Real street imagery MAE (m), Carnot et al. 2025 (Cyclomedia, 786 images): total; <5 m; 5-10 m; 10-20 m; >20 m; "construction" class |
|---|---|---|---|
| Depth Anything V2 ViT-L (metric fine-tune) | No | 0.045 / 1.861 (in-domain fine-tune, Table 4b) | DAny-B: 9.0; 1.5; 3.9; 9.7; 14.4; 10.9 |
| ZoeDepth | No | 0.054 / 2.281 (as reported in Depth Anything V2 Table 4b; ZoeDepth's own paper gives KITTI REL 0.057) | not evaluated |
| Metric3D v2 ViT-L | Yes ("accurate knowledge of camera intrinsic parameters becomes imperative") | zero-shot 0.052 / 2.511; fine-tuned 0.044 / 1.985 (Table I) | M3D-V: 5.6; 1.7; 1.5; 3.5; 11.4; 6.4 |
| UniDepth-V | No (predicts intrinsics; "flexibly allows for the incorporation of additional camera information") | zero-shot A.Rel 4.21% / RMS 1.75 (Table 3) | UniD-B: 5.7; 1.3; 1.4; 5.0; 11.0; 5.5 |
| Depth Pro | No (own focal-length head) | no KITTI result in the paper | DPro-1: 13.7; 2.2; 3.2; 13.8; 26.9; 9.9 |
| Laina 2016 FCNN as used by Krylov et al. 2018 (GSV, 640 px, FOV 90) | n/a | n/a | depth-only geotags: mean 3.2 m, median 2.9 m, 95% 6.8 m (Table 2) |

Sources: https://arxiv.org/abs/2406.09414 ; https://arxiv.org/abs/2302.12288 ;
https://arxiv.org/abs/2404.15506 ; https://arxiv.org/abs/2403.18913 ; https://arxiv.org/abs/2410.02073 ;
https://arxiv.org/abs/2509.14839 ; https://arxiv.org/abs/1708.08417 (all accessed 2026-12-02).
Carnot et al. define the metric as "the mean absolute error (MAE) in meters" and conclude "we
do not observe a clear advantage for models that use camera intrinsics as input"; their
best model places traffic signs 4.4 m from truth on average. None of the depth papers mention
Google Street View. Inference: at 5 to 15 m, the best models are within 1.3 to 1.7 m on
high-resolution imagery; a 640 px FOV 20 tile is a narrow crop with a known focal length
(f = 320 / tan(10 deg) px), which Metric3D needs and the others can take, but no one has
measured these models on such crops.

Camera height and ground-contact distance. Google does not document the camera height: it is
absent from the Static API, metadata and JavaScript reference pages and from Anguelov et al.
2010, whose only related sentence is that the R5 camera "was mounted on a custom-hinged mast,
allowing the camera to be retracted when the vehicle passed under low bridges". Values used
in prior work:

| Work | Camera height used | How obtained | Result |
|---|---|---|---|
| Project Sidewalk estimator (2021 to date) | 2.341 m | Regression on labels with GSV depth truth | median 1.38 m (0.40 m on fresh depth truth) |
| Laumer et al. 2020 | 3 m | "average camera height above ground of 3 meters", no source | no metre error reported |
| Tan and Zhang, UrbanVGGT (arXiv 2603.22531) | 2.5 m | "fixed prior for Google Street View car imagery"; sweep 2.0 to 3.0 m | sidewalk width MAE 0.252 m at 2.5 m, 0.384 m at 2.0 m, 0.349 m at 3.0 m; warns "variation in mounting height across vehicle generations may introduce systematic bias" |
| Ulicny et al. 2023 (not GSV) | 2.18 m | Inferred from ground-level drains | sign height error about 20 cm |

Sources: https://github.com/ProjectSidewalk/SidewalkWebpage/blob/develop/docs/label-latlng-estimation.md ;
https://arxiv.org/abs/2002.01708 ; https://arxiv.org/abs/2603.22531 ; https://arxiv.org/abs/2305.08232 ;
https://www.cvlibs.net/projects/autonomous_vision_survey/literature/Anguelov2010COMPUTER.pdf (all accessed 2026-12-02).
All of these assume flat ground and a level camera. The Static API's pitch is "relative to
the Street View vehicle" and "often, but not always, flat horizontal", so `elevation_from_pixel`
inherits the vehicle's slope. Inference: with h = 2.4 m the ground-contact distance is
h / tan(depression), which changes by about 0.8 m per degree at 10 m, so a 3 deg street slope
moves a 10 m estimate by 2 to 3 m.

## 5. Multi-view association and triangulation of street objects

| Work | Imagery | Association across views | Geometry rule | Positional error |
|---|---|---|---|---|
| Krylov, Kenny, Dahyot 2018, Remote Sensing 10(5):661 | GSV, "4 parts, each with a 90° field of view at 640 × 640 pixels", panoramas every 5 to 10 m | Geometry only. Appearance "neither provides satisfactory quality of matching due to the strong degree of similarity between the objects"; MRF over all pairwise ray intersections; "Any intersection x is considered in X, only if d1, d2 < 25m"; objects "at least 1m apart"; clusters with 1 m intra-cluster distance; single-camera rays discarded ("we choose to discard such rays") | Monocular depth as a soft unary term; no minimum intersection angle | Poles, Dublin, 41 with ground truth, all seen from >= 2 panoramas: mean 0.98 m, median 1.04 m, 95% 2.07 m; "the geotags rely entirely on the accuracy of the input camera coordinates provided with GSV imagery" |
| Krylov and Dahyot 2018, ICIP | GSV plus lidar, Dublin | Same MRF plus lidar term | 25 m cut-off | "95% empirical confidence interval is of 4.4m" (traffic lights) |
| Krylov and Dahyot 2018, ECML PKDD workshops | Mapillary vs GSV | Same MRF plus "a unary bearing-based term is added to penalize intersections defined by rays with a small intersection angle because these are particularly sensitive to camera position noise", ub = zi(1 − alpha/90) | Mapillary poses refined with OpenSfM | Recall at 2 m: Mapillary 9.8%, GSV 51%; at 5 m: 27% vs 75%; at 10 m: 65% vs 91% |
| Liu, Ulicny, Manzke, Dahyot 2021 (arXiv 2108.06302) | GSV, 112 panoramas, Dublin | Krylov MRF after SfM pose refinement | SfM "corrected the bearing and position information on average by 4.36 degrees and 0.71 meters" | Traffic lights mean 2.71 m baseline, 2.53 m after correction, 2.48 m with OSM prior |
| Nassar, Lefevre, Wegner 2019 (ICCV) and GeoGraph 2020 | GSV panoramas 2048x1024 (Pasadena trees), Mapillary | Learned: Siamese re-identification with "noisy relative camera pose as weak supervision"; GMD "location in latitude and longitude as well as yaw are rather inaccurate" | Flat-terrain projection then learned regression; no triangulation | MAE: single view 77.41 m, naive multi-view 70.16 m, learned 3.13 m (Pasadena), 4.36 m (Mapillary); GeoGraph 2.75 m with 4 views |
| Timofte, Zimmermann, Van Gool 2009/2014 | Own van, 8 calibrated cameras, image every metre, SfM plus GPS | Pairwise correspondences on "the epipolar line for the camera pair" with "the same" recognised subclass; MDL picks the smallest 3D hypothesis set | Supporting views within 50 m facing the sign | "average accuracy of localisation ... is 24.54 cm. 90% ... within 50 cm" |
| Hebbalaguppe et al. 2017 (WACV) | GSV | Triangulation after recognition (abstract via OpenAlex index: "use of triangulation to estimate the object coordinates from sensor plane coordinates"); patent US10360247B2 uses SIFT matches between two cameras | Two cameras | Not accessible (paywalled); Krylov et al. report their own relative-distance metric "improves on 70% average reported in [10]" |
| Campbell, Both, Sun 2019 (CEUS 77) | GSV | Not accessible (full text paywalled); the "5.097 m MAE" sometimes attributed to it belongs to Pedersen and Torp 2021, who used phone imagery | unverified | unverified |
| Mapillary map features (help centre, updated 2024-12-10) | Crowd imagery, SfM-refined poses | "an object must be detected in at least two (for traffic signs) or three (for all other point features) images"; "The accuracy of a map feature position is influenced by the accuracy of image locations." | Triangulation after SfM | No metre figure published |
| Tsai and Chang 2012, ISPRS Annals I-4 | Two GSV panoramas, surveyed building (Taiwan) | Manual point picking | Intersection and resection with Google's pose | "root-mean-squared errors of ±0.522m, ±1.230m, and ±5.779m for intersection and ±0.142m, ±1.558m, and ±5.733m for resection in X, Y, and h"; "the errors in Google provided GSV positional parameters dominate the errors in geometric intersection"; "The intersection angle of a POI from the two adjacent GSV panoramas may be too sharp to cause significant error"; angular resolution "about 1.63 minutes/pixel" at zoom 5 |
| Bruno and Roncella 2019, ISPRS Archives XLII-2/W9 | GSV panoramas, Parma, "average base-length equal to 10 m" | SfM | Camera centres vs ground control | "residuals on camera centre position can be used to evaluate the level of accuracy of GPS data (i.e. ca. 4÷6 meters)"; "No information is provided by Google on the GPS equipment used, nor on precisions and expected accuracy." |
| Ning, Li, Yu, Yin 2025 (arXiv 2505.24076) | GSV, stop signs with known size | Single view, known object dimension | Ray plus size | "horizontal RMSE ... is 2.54 m, the mean error is 1.96 m, and the median error is 1.49 m"; "typically within a range of 1 to 5 meters horizontally in optimal conditions" |

Sources: https://www.mdpi.com/2072-4292/10/5/661 and https://arxiv.org/abs/1708.08417 ;
https://mural.maynoothuniversity.ie/15253/1/RD_object%20geolocation.pdf ;
https://mural.maynoothuniversity.ie/15249/1/RD_object.pdf ; https://arxiv.org/abs/2108.06302 ;
https://arxiv.org/abs/1907.10892 ; https://arxiv.org/abs/2003.10151 ;
https://btsd.ethz.ch/shareddata/publications/Timofte-WACV-2009.pdf ;
https://api.openalex.org/works/doi:10.1109/WACV.2017.86 ; https://patents.google.com/patent/US10360247B2/en ;
https://help.mapillary.com/hc/en-us/articles/115002332165-Map-features ;
https://isprs-annals.copernicus.org/articles/I-4/305/2012/ ;
https://isprs-archives.copernicus.org/articles/XLII-2-W9/181/2019/ ;
https://arxiv.org/abs/2505.24076 (all accessed 2026-12-02).

What Google says about its own camera positions. Anguelov et al. 2010: "We use the GPS,
wheel encoder, and inertial navigation sensor data logged by the vehicles to obtain these
estimates. An online Kalman-filter-based algorithm is deployed on the vehicles ... Once the
pose based on sensor fusion is computed, we align or snap the pose to a map of the road
network. ... Using this model, we optimally transform the sensor pose into accurate
road-positioning data. Among other things, this 'road-based' pose permits us to provide
navigation controls inside Street View to move along the road graph, display approximate
street address information". The article does not say which pose the API publishes. Depth:
"Imagery from new Street View vehicles is accompanied by laser range scans", older imagery
"we recover the depth by computing optical flow between successive images of the street
facade". Klingner, Martin and Roseborough 2013: "The absolute pose of the vehicle path is
accurate to about 10 meters in the worst case, due to multipath GPS issues in dense urban
cores." "The relative pose along the vehicle path is extremely accurate (sub-centimeter)".
After SfM correction, constraint residuals fall from 0.30 / 1.5 / 5.0 m (10th / 50th / 90th
percentile) to 0.03 / 0.2 / 0.8 m, orientation from 0.05 / 0.3 / 2.0 deg to 0.03 / 0.2 /
1.2 deg (Table 1); "we lack ground truth pose for our vehicle trajectories." Google's
"Street View ready (pro grade)" specification ("all hardware, timing, and data requirements
for advanced 360 cameras") requires "Horizontal position accuracy: 2.5 meters (circular error
probable (CEP), 50%, 24 hours static >6 SVs)"; it is a camera-maker specification, not a
statement about Google's own fleet.
Sources: https://www.cvlibs.net/projects/autonomous_vision_survey/literature/Anguelov2010COMPUTER.pdf
(IEEE Computer 43(6), listed at https://research.google/pubs/pub36899/);
https://www.cv-foundation.org/openaccess/content_iccv_2013/papers/Klingner_Street_View_Motion-from-Structure-from-Motion_2013_ICCV_paper.pdf ;
https://developers.google.com/streetview/ready/specs-prograde (all accessed 2026-12-02).

Summary of measured GSV camera-position error (independent, small samples): 0.14 m and
1.56 m horizontal RMS over two panoramas (Tsai and Chang 2012); about 4 to 6 m camera-centre
residuals in a Parma square (Bruno and Roncella 2019); 0.71 m average SfM correction over
112 Dublin panoramas (Liu et al. 2021); Google's own "about 10 meters in the worst case"
before SfM (Klingner 2013). No large-sample study against GNSS truth and no study in Portugal
was found. No peer-reviewed statement that the published panorama coordinates are snapped
to the road centreline was found; Anguelov 2010 describes road snapping of the pose for
navigation without saying which pose is published.

## 6. What this implies for the eight hypotheses and the four ideas

H1, facade line through the target. No prior work places a single-view reading on a line
through the address point. Every single-view method used depth (Google patents, Sidewalk until
2020, Krylov's depth term), flat ground plus camera height for objects touching the ground
(Sidewalk, Laumer, UrbanVGGT), or a known facade from footprints (Sharifi Noorian 2020;
Mapillary and Overture 2026, 4.26 m average error even with footprints). Google's patents treat
the address coordinate as unreliable by design ("even where the extrapolation of the address'
latitude/longitude position was inaccurate"). Inference: if the target is off the facade by
d metres and the ray meets the facade direction at angle theta, the along-street shift is
d / tan(theta): with d = 5 m (a road-snapped point) and theta = 45 deg the shift is 5 m, at
theta = 20 deg it is 14 m, both larger than the 3 to 8 m door spacing. The literature supports
the hypothesis indirectly: nobody trusted the address point for this.

H2, triangulation rarely fires. Prior work triangulates tall roadside objects (poles, traffic
lights, trees) that are visible from many panoramas; Krylov et al. still needed every object
in >= 2 panoramas within 25 m and discarded single-camera rays, and Mapillary requires 2 to 3
detections. Camera-position error, not bearing error, dominates: Tsai and Chang found Google's
positional parameters "dominate the errors in geometric intersection" and list sharp
intersection angles as an error source; Krylov and Dahyot added a penalty linear in the
intersection angle rather than a hard cut. Inference: at 32 px per degree a 16 px box-centre
error is 0.5 deg, or 0.13 m at 15 m, so bearing error is small; measured camera errors of
0.1 to 1.6 m (Tsai) fit inside `RAY_CONSISTENCY_M = 3`, but the 4 to 6 m Parma residuals
(Bruno and Roncella) and the up-to-10 m worst case (Klingner) do not. The 3 m check is at the
edge of the reported camera error, so failures are expected on some streets; no figure for
Portugal exists. The low rate is mostly geometric: a 10 cm plate on a wall is readable from
far fewer panoramas than a pole.

H3, merging by number string. No prior work associates detections across views by OCR
string. Krylov et al. tried appearance matching and rejected it for identical objects; they
and Mapillary associate by geometry alone; Timofte et al. require epipolar consistency and the
same class. Google's US9436886B2 disambiguates readings by the range of numbers expected near
the capture point rather than by string identity. Inference: string-only merging has no
support in the literature; geometry-first association (merge only readings whose rays are
consistent, then compare strings) is what all cited systems do.

H4, conflict drop removes the true label. No prior work has an equivalent rule. The nearest
analogues are Krylov's sparsity assumption (objects "at least 1m apart") and Liu et al. 2014,
who forbid two entrances closer than "tau1 = 1.5(meter)" on a facade. Both are priors over
positions, not a winner-takes-all on read counts. Inference: at 1.5 m with one-camera
placements whose along-street error is several metres (H1), the rule compares positions that
are themselves wrong; the literature offers no evidence either way on the tile-count ratio.

H5, inference between bracketing plates never fires. Address interpolation along a block is
in three Google patents (US8031940B2 linear interpolation between block ends; US8938091B1
"halfway between the two known latitude/longitude positions"; US8577604B1 block length over
address count), always as a fallback and never with an accuracy figure. No paper evaluates it.
Inference: the rule needs two correctly placed same-parity plates on the target's side; with
H1 placements, that precondition rarely holds, which matches "never fired".

H6, parity and side of street ignored. No prior work found that uses odd/even parity for
house-number placement; US9436886B2 uses an expected number range near the capture point.
OSM practice ties numbers to entrances but gives no imagery workflow. No evidence either way.

H7, the readable ceiling near 60%. No study measures the fraction of addresses whose number
is readable from street imagery. The one comparable figure is Ho et al. 2023: "197 (48.17%)
houses' front doors were visible" in GSV for the 483 houses of their study area. Goodfellow's 83 to 89% coverage
is per detected image patch, not per address, and Google's "one-third of addresses globally
... improved" is an impact figure, not a visibility rate. The 48% door-visibility figure is
consistent with the 26/44 (59%) measured in Stage 2.

H8, noisy reference labels. Google's statement that house-number reading "improved" the
location of over one-third of addresses globally shows address coordinates are commonly
wrong at scale (inference from an impact claim). Krylov et al. used a ground-truth set whose
"GPS-accuracy ... is not homogeneous" only for recall and precision, not for position error,
and Tsai and Chang attribute intersection error to Google's parameters, not to the pickers.
Nobody in the cited work evaluated against a registry number without a visual check.

Idea 1, let the VLM choose the door with geometry in the prompt. No prior work found. The
nearest is Nassar et al., who feed noisy camera pose to a network as a soft constraint and
reach 2.75 to 3.13 m MAE on trees, versus 70 m for naive multi-view projection; this is a
trained regression on 6,000 labelled trees, not a prompted model. Inference: a VLM given the
target bearing and the plates' bearings is doing the same job without training data, and no
measurement of it exists.

Idea 2, estimate the facade from imagery. Prior work does this only with footprints (OSM,
Overture) or lidar, or scale-free (Pan 2015). Metric depth models are 1.3 to 1.7 m MAE below
10 m on high-resolution imagery and 5.5 to 6.4 m on the "construction" class overall (Carnot
2025); Krylov's depth-only geotags were 3.2 m mean on GSV FOV 90 tiles. Even Google's own
depth is a plane model with facades that "differ by a couple of metres" between captures.
Inference: a facade-distance error of 1.5 to 3 m, projected along a ray at 20 to 45 deg to the
facade, gives 1.5 to 8 m along the street, comparable to door spacing; this would improve on
a road-snapped target but is unlikely to separate neighbours by itself.

Idea 3, address points of other numbers as anchors. This is the oldest Google method:
US7917286B2 estimates the expected address range from camera GPS and constrains OCR to it;
US9436886B2 accepts readings in "a range of building numbers that are expected to be near"
the capture location, explicitly to survive inaccurate address extrapolation; US8938091B1
notes that each confirmed address improves "estimates when converting neighboring locations".
Laumer et al. 2020 used address coordinates only as a 50 m search anchor. No accuracy
figures exist for anchoring along the street. The method is attested; its precision is not.

Idea 4, high-precision low-coverage mode (two-camera agreement only). Supported by every
multi-view system: Krylov et al. discard single-camera rays "to increase robustness";
Mapillary requires two or three detections; Krylov and Dahyot's GSV recall at 2 m was 51% and
at 5 m 75% for traffic lights seen from several panoramas. Inference: for plates the
two-camera fraction is far lower (Stage 2: one row with margin), so this mode trades most of
the coverage for a precision that the literature suggests is around 1 to 2 m, still at the
scale of door spacing.

## 7. Open questions the literature does not answer

- The accuracy of the Static API's camera `location` in Portuguese streets, and whether it is
  the sensor-fusion pose or the road-snapped pose described by Anguelov et al. 2010.
- Metric depth error of current models on a 640 px FOV 20 crop with known focal length.
- Any positional accuracy for a house number or door placed from GSV without depth or
  footprints; all cited door-level results used depth maps or footprints.
- Whether text-string association across views (our S3) has ever been measured.
- The readable-number ceiling per address in any European country.
- Google's camera height and whether it changed across vehicle generations.

## 8. Sources

All accessed 2026-12-02. Google documentation and terms:
https://developers.google.com/maps/documentation/streetview/request-streetview ;
https://developers.google.com/maps/documentation/streetview/metadata ;
https://developers.google.com/maps/documentation/streetview/usage-and-billing ;
https://developers.google.com/maps/documentation/javascript/reference/street-view ;
https://developers.google.com/maps/documentation/javascript/reference/street-view-service ;
https://developers.google.com/streetview/ready/specs-prograde ;
https://cloud.google.com/maps-platform/terms (section 3.2.3) ;
https://cloud.google.com/maps-platform/terms/maps-service-terms

Google publications and patents: Anguelov et al. 2010, IEEE Computer 43(6),
https://research.google/pubs/pub36899/ (text read from
https://www.cvlibs.net/projects/autonomous_vision_survey/literature/Anguelov2010COMPUTER.pdf) ;
Klingner, Martin, Roseborough 2013, ICCV,
https://www.cv-foundation.org/openaccess/content_iccv_2013/papers/Klingner_Street_View_Motion-from-Structure-from-Motion_2013_ICCV_paper.pdf ;
Goodfellow et al. 2013, https://arxiv.org/abs/1312.6082 ; Wojna et al. 2017,
https://arxiv.org/abs/1704.03549 ; Ibarz and Banerjee 2017,
https://research.google/blog/updating-google-maps-with-deep-learning-and-street-view/ ;
patents https://patents.google.com/patent/US7917286B2/en , .../US8031940B2/en ,
.../US8577604B1/en , .../US8938091B1/en , .../US9436886B2/en

House numbers, doors, entrances: Netzer et al. 2011, http://ufldl.stanford.edu/housenumbers/ ;
Liu et al. 2014, https://vision.cs.uiuc.edu/~vhedau2/Publications/SUNw-2014_entrance_detection.pdf ;
Saha et al. 2019,
https://makeabilitylab.cs.washington.edu/media/publications/Saha_ProjectSidewalkAWebBasedCrowdsourcingToolForCollectingSidewalkAccessibilityDataAtScale_CHI2019.pdf ,
https://github.com/ProjectSidewalk/SidewalkWebpage/issues/2374 ,
https://github.com/ProjectSidewalk/SidewalkWebpage/blob/develop/docs/label-latlng-estimation.md ,
https://github.com/ProjectSidewalk/sidewalk-panorama-tools/blob/master/docs/depth.md ;
Sharifi Noorian et al. 2020, https://repository.tudelft.nl/file/File_33275dcf-15a4-4934-b1e6-932c511986c5 ;
Laumer et al. 2020, https://arxiv.org/abs/2002.01708 ; Ho et al. 2023, https://arxiv.org/abs/2306.03050 ;
Tasyurek and Ozturk 2023, https://pmc.ncbi.nlm.nih.gov/articles/PMC10403189/ ;
Rantala and Howard 2026, https://blog.mapillary.com/update/2026/01/14/detecting-building-entrances ;
Mapillary help, https://help.mapillary.com/hc/en-us/articles/115002332165-Map-features

Monocular geometry: Criminisi, Reid, Zisserman 2000,
https://www.robots.ox.ac.uk/~vgg/publications/2000/Criminisi00a/ ; Pan, Hebert, Kanade 2015,
https://www.cv-foundation.org/openaccess/content_cvpr_2015/papers/Pan_Inferring_3D_Layout_2015_CVPR_paper.pdf ;
Yuan and Cheriyadat 2016, https://arxiv.org/abs/1601.07630 ; Wu, Zeng, Fu 2021,
https://arxiv.org/abs/2107.02462 ; Depth Anything V2, https://arxiv.org/abs/2406.09414 ;
ZoeDepth, https://arxiv.org/abs/2302.12288 ; Metric3D v2, https://arxiv.org/abs/2404.15506 ;
UniDepth, https://arxiv.org/abs/2403.18913 ; Depth Pro, https://arxiv.org/abs/2410.02073 ;
Carnot et al. 2025, https://arxiv.org/abs/2509.14839 ; Tan and Zhang (UrbanVGGT),
https://arxiv.org/abs/2603.22531 ; Ulicny et al. 2023, https://arxiv.org/abs/2305.08232

Multi-view association and GSV pose accuracy: Krylov, Kenny, Dahyot 2018,
https://www.mdpi.com/2072-4292/10/5/661 and https://arxiv.org/abs/1708.08417 ; Krylov and
Dahyot 2018 (ICIP), https://mural.maynoothuniversity.ie/15253/1/RD_object%20geolocation.pdf ;
Krylov and Dahyot 2018 (ECML PKDD workshops), https://mural.maynoothuniversity.ie/15249/1/RD_object.pdf ;
Liu, Ulicny, Manzke, Dahyot 2021, https://arxiv.org/abs/2108.06302 ; Nassar, Lefevre, Wegner
2019, https://arxiv.org/abs/1907.10892 ; Nassar et al. 2020, https://arxiv.org/abs/2003.10151 ;
Timofte, Zimmermann, Van Gool 2009/2014, https://btsd.ethz.ch/shareddata/publications/Timofte-WACV-2009.pdf
and https://link.springer.com/article/10.1007/s00138-011-0391-3 ; Hebbalaguppe et al. 2017,
abstract via https://api.openalex.org/works/doi:10.1109/WACV.2017.86 (full text not accessible)
and https://patents.google.com/patent/US10360247B2/en ; Tsai and Chang 2012,
https://isprs-annals.copernicus.org/articles/I-4/305/2012/ ; Bruno and Roncella 2019,
https://isprs-archives.copernicus.org/articles/XLII-2-W9/181/2019/ ; Ning, Li, Yu, Yin 2025,
https://arxiv.org/abs/2505.24076

Not verifiable at a primary source and therefore not used for any figure: Campbell, Both,
Sun 2019 (CEUS; full text paywalled); Hebbalaguppe et al. 2017 localisation error; any Google
statement of camera height or published-position accuracy; any claim that panorama
coordinates are snapped to the road centreline; any house-number result for Portugal or
Europe; any dataset pairing house-number images with plate coordinates.
