// Shared queries for the Manual Trading page.
import { useQuery } from '@tanstack/react-query';
import { wickwall } from '../../services/api';
import { qk } from '../../services/servers';

export const useDiscipline = () => useQuery({ queryKey: qk('ww-discipline'), queryFn: () => wickwall.discipline().then((r) => r.data), refetchInterval: 20000 });
