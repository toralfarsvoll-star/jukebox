/* Brukes av index.html og vaer.html. Øk ?v= i begge når denne endres. */
/* Egne, enkle værtegn i en rute på 24 × 24. Navnene er symbol_code fra MET, for eksempel «lightrainshowers_day». */
function weatherIcon(code){
  const night=code.endsWith('_night'),line=(d,c)=>'<path d="'+d+'" stroke="'+c+'"/>',cloud='#cfc3cb',sun='#e3bd76',wet='#7db4dc';
  const sky=night?'M15 3.5a6 6 0 1 0 5.5 8.5A5 5 0 0 1 15 3.5z':'M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4';
  if(/^clearsky/.test(code))return line(sky,sun);
  if(/^fog/.test(code))return line('M4 8h16M6 12h12M4 16h16',cloud);
  let marks='';
  if(/^(fair|partlycloudy)|showers/.test(code))marks+=night?line('M14 5.5a4 4 0 0 1 3.5-3.6 4.2 4.2 0 1 0 3.8 6A4 4 0 0 1 14 5.5z',sun):line('M13.2 5.2a3.6 3.6 0 1 1 5.3 4.7M17 1v1.2M22.8 6.5h-1.2M21.200 2.400l-.9.9M12.800 2.400l.9.9',sun);
  marks+=line('M6.500 16a3.700 3.700 0 0 1-.3-7.400 5 5 0 0 1 9.500 1.100A3.200 3.200 0 0 1 16 16z',cloud);
  if(/snow/.test(code))marks+=line('M8 19v3M6.700 19.700l2.600 1.600M9.300 19.700l-2.600 1.600M14 19v3M12.700 19.700l2.600 1.600M15.300 19.700l-2.600 1.600','#e2d4d0');
  else if(/sleet/.test(code))marks+=line('M8.500 18.500l-1 3',wet)+line('M14 19v3M12.700 19.700l2.600 1.600M15.300 19.700l-2.600 1.600','#e2d4d0');
  else if(/rain/.test(code))marks+=line(/light/.test(code)?'M11.500 18.500l-1 3':/heavy/.test(code)?'M7 18.500l-1.300 4M10.500 18.500l-1.300 4M14 18.500l-1.300 4M17.500 18.500l-1.300 4':'M8.500 18.500l-1 3M13.500 18.500l-1 3',wet);
  if(/thunder/.test(code))marks+=line('M12.500 11l-2 3.500h3l-2 3.500',sun);
  return marks;
}
